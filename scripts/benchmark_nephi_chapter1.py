"""Compare initial translations of 1 Nephi 1 with an optional chapter prepass."""

import argparse
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import UUID

from sqlalchemy import select

from ai_translator.db.models import Document, Project, TranslationVersion
from ai_translator.db.session import make_engine, make_session_factory, sqlite_url
from ai_translator.evaluation.config import EvaluationConfig
from ai_translator.evaluation.errors import EvaluationError
from ai_translator.evaluation.service import EvaluationService
from ai_translator.translation.config import TranslationConfig
from ai_translator.translation.errors import TranslationError
from ai_translator.translation.ollama import OllamaClient
from ai_translator.translation.reporting import side_by_side_report
from ai_translator.translation.service import TranslationService
from chapter_reference_map import build_document_chapter_map
from nephi_chapter1_quality import assert_models_available, check_candidate


ROOT = Path(__file__).resolve().parents[1]
MODELS = ("olmo-3:7b-instruct", "granite3.3:8b")
TROUBLE_VERSES = "2,7-11,14,17-20"


def parse_verses(value):
    verses = set()
    for section in value.split(","):
        if not re.fullmatch(r"[1-9][0-9]*(?:-[1-9][0-9]*)?", section.strip()):
            raise argparse.ArgumentTypeError("Use verse numbers and ranges, such as 2,7-11,17-20")
        endpoints = [int(number) for number in section.split("-")]
        if not 1 <= endpoints[0] <= endpoints[-1] <= 20:
            raise argparse.ArgumentTypeError("Use ascending verse ranges within 1–20")
        verses.update(range(endpoints[0], endpoints[-1] + 1))
    return verses


def render_report(session, results, baselines, verses, judge, context_size, *, prepass=False):
    keys = {f"1:1:{verse}" for verse in verses}
    versions = [item["candidate"]["version_id"] for item in results
                if item["candidate"]["translated_chunks"]]
    context = f"{context_size} tokens" if context_size else "the Ollama default"
    lines = [
        "# 1 Nephi 1 model benchmark", "",
        f"Verses {', '.join(map(str, sorted(verses)))}. Judge `{judge}`. "
        f"Generation context is {context}.",
        "Initial translations share a source-only chapter reference map." if prepass
        else "Initial translations use the standard neighboring-verse context.",
        "",
        "| Model | Verses written | Fidelity | Verses with verified meaning issues | Other flagged verses | Readability | Generation time |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for item in results:
        candidate = item["candidate"]
        fidelity, readability = item["fidelity"], item["readability"]
        verified = other = fidelity_score = reading_score = "—"
        if fidelity is not None:
            flags = fidelity["flagged_verses"]
            verified = sum(bool(flag["verified_meaning_issues"]) for flag in flags)
            other = sum(not flag["verified_meaning_issues"] for flag in flags)
            if fidelity["evaluation_status"] == "completed" and fidelity["score"] is not None:
                fidelity_score = f'{fidelity["score"]:.1f}'
        if readability is not None and readability["status"] == "completed" and readability["score"] is not None:
            reading_score = f'{readability["score"]:.1f}'
        lines.append(
            f'| `{candidate["model_name"]}` | {candidate["translated_chunks"]}/{len(verses)} | '
            f'{fidelity_score} | {verified} | {other} | {reading_score} | {item["generation_seconds"]:.1f} s |'
        )
    lines.extend(["", "Fidelity and readability are judge scores out of 100. "
                  "Model findings are review cues. A dash denotes a pending or unavailable result.", ""])
    if versions or baselines:
        if baselines:
            lines.extend(["Saved baseline versions are included for visual comparison.", ""])
        lines.append(side_by_side_report(session, [*versions, *baselines], segment_keys=keys))
    lines.extend(["## Fidelity findings", ""])
    for item in results:
        candidate, fidelity = item["candidate"], item["fidelity"]
        lines.extend([f'### {candidate["model_name"]}', ""])
        if fidelity is None:
            lines.append(candidate["error"] or "Fidelity evaluation pending.")
        elif fidelity["flagged_verses"]:
            for flag in fidelity["flagged_verses"]:
                lines.append(f'- **{flag["reference"]}** — {", ".join(flag["reasons"])}.')
                for issue in flag["verified_meaning_issues"]:
                    lines.append(f'  - {issue["description"]}')
        else:
            lines.append("The judge raised no verse flags.")
        readability = item["readability"]
        if readability and readability["error"]:
            lines.append(f'Readability evaluation error. {readability["error"]}')
        lines.append("")
    return "\n".join(lines)


def write_results(args, session, results, baselines, judge, context_size):
    report = render_report(session, results, baselines, args.verses, judge, context_size, prepass=args.prepass)
    files = {
        "side-by-side.md": report,
        "results.json": json.dumps({
            "verses": sorted(args.verses), "judge": judge, "chapter_prepass": args.prepass, "results": results,
        }, ensure_ascii=False, indent=2, default=str) + "\n",
    }
    for name, content in files.items():
        path = args.output_dir / name
        pending = path.with_suffix(path.suffix + ".tmp")
        pending.write_text(content, encoding="utf-8")
        pending.replace(path)


def run_benchmark(args, translation, evaluation, models, judge, session, baselines):
    document = args.document
    if document is None:
        documents = session.scalars(select(Document.id).join(Project).where(
            Project.name == args.project, Document.domain == "scripture",
        )).all()
        if len(documents) != 1:
            raise ValueError(f"Expected one scripture document in {args.project!r}. Supply --document.")
        document = documents[0]
    for baseline_id in baselines:
        baseline = session.get(TranslationVersion, baseline_id)
        if (baseline is None or baseline.translation.document_id != document
                or baseline.translation.task_kind != "simplification"
                or baseline.translation.target_locale != "en"
                or baseline.translation.target_reading_level != "4th grade"):
            raise ValueError(f"Baseline {baseline_id} must be an English fourth-grade draft for this document.")

    generator = OllamaClient(translation.base_url, timeout_seconds=translation.timeout_seconds)
    evaluator = OllamaClient(evaluation.base_url, timeout_seconds=evaluation.timeout_seconds)
    translator = TranslationService(session, generator)
    evaluator_service = EvaluationService(session, evaluator)
    reference_map = None
    if args.prepass:
        print(f"Building a source-only chapter reference map with {judge.model_name}", flush=True)
        chapter_map = build_document_chapter_map(session, document, evaluator, evaluation, judge)
        reference_map = chapter_map["by_key"]
        (args.output_dir / "chapter-reference-map.json").write_text(
            json.dumps(chapter_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    results = []
    for model in models:
        print(f"Generating with {model.model_name}", flush=True)
        started = perf_counter()
        candidate, = translator.translate_document(
            document_id=document, target_locale="en", task_kind="simplification",
            target_reading_level="4th grade", config=translation, model_selection=[model.alias],
            book="1 Nephi", chapter=1, verse_numbers=args.verses,
            chapter_reference_map=reference_map,
            progress_callback=lambda message: print(message, flush=True),
        )
        item = {"candidate": asdict(candidate), "generation_seconds": perf_counter() - started,
                "fidelity": None, "readability": None}
        results.append(item)
        write_results(args, session, results, baselines, judge.model_name, translation.num_ctx)
    for item in results:
        candidate = item["candidate"]
        if candidate["status"] != "completed":
            continue
        version_id = candidate["version_id"]
        print(f'Evaluating {candidate["model_name"]} with {judge.model_name}', flush=True)
        item["fidelity"] = check_candidate(session, evaluator, evaluation, judge.alias, version_id)
        write_results(args, session, results, baselines, judge.model_name, translation.num_ctx)
        readability, = evaluator_service.evaluate_translation_version(
            translation_version_id=version_id, config=evaluation if args.prepass else replace(evaluation, batch_size=1),
            plugin_selection=["readability"], model_selection=[judge.alias],
            progress_callback=lambda message: print(message, flush=True),
        )
        item["readability"] = asdict(readability)
        write_results(args, session, results, baselines, judge.model_name, translation.num_ctx)


def main():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verses", type=parse_verses, default=TROUBLE_VERSES)
    parser.add_argument("--models", default=",".join(MODELS), help="Comma-separated generation model aliases or tags")
    parser.add_argument("--prepass", action="store_true", help="Use a shared source-only chapter reference map")
    parser.add_argument("--database", type=Path, default=ROOT / "ai_translator.db", help="Source SQLite database")
    parser.add_argument("--project", default="Book of Mormon - Simplified")
    parser.add_argument("--document", type=UUID, help="Scripture document ID in the source database")
    parser.add_argument("--translation-config", type=Path, default=ROOT / "ai-translator.toml")
    parser.add_argument("--evaluation-config", type=Path, default=ROOT / "ai-translator-evaluation.toml")
    parser.add_argument("--judge", default="qwen", help="Configured evaluator alias")
    parser.add_argument("--baseline-file", type=Path, help="Optional comparison file with one saved version UUID per line")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "reports" / f"nephi-chapter1-benchmark-{stamp}")
    args = parser.parse_args()
    source_path = args.database.expanduser().resolve()
    if not source_path.is_file():
        parser.error(f"Database file not found: {source_path}")
    if args.output_dir.exists():
        parser.error(f"Output directory already exists: {args.output_dir}")
    baselines = ([UUID(line.strip()) for line in args.baseline_file.read_text().splitlines() if line.strip()]
                 if args.baseline_file else [])
    translation = TranslationConfig.from_file(args.translation_config)
    evaluation = EvaluationConfig.from_file(args.evaluation_config)
    models = translation.resolve_models([model.strip() for model in args.models.split(",") if model.strip()])
    judge, = evaluation.resolve_models([args.judge])
    if judge.model_name in {model.model_name for model in models}:
        parser.error("Choose an evaluator model other than the benchmark models.")
    assert_models_available(translation, models)
    assert_models_available(evaluation, [judge])
    args.output_dir.mkdir(parents=True, exist_ok=False)

    with TemporaryDirectory(prefix="nephi-benchmark-") as temporary:
        copy_path = Path(temporary) / "benchmark.db"
        with closing(sqlite3.connect(f"{source_path.as_uri()}?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(copy_path)) as copy:
                source.backup(copy)
        engine = make_engine(sqlite_url(copy_path))
        try:
            with make_session_factory(engine)() as session:
                run_benchmark(args, translation, evaluation, models, judge, session, baselines)
        finally:
            engine.dispose()
    report_path = args.output_dir / "side-by-side.md"
    print(f"Benchmark report: {report_path.resolve()}")


if __name__ == "__main__":
    try:
        main()
    except (EvaluationError, TranslationError, ValueError, OSError, sqlite3.Error) as exc:
        raise SystemExit(str(exc)) from exc
