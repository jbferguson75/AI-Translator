"""Preflight local models and check synthesized verses before handoff."""

import argparse
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
from uuid import UUID

from sqlalchemy import select

from ai_translator.db.models import Chunk, EvaluationResult, TranslationSegment, TranslationVersion
from ai_translator.db.session import make_engine, make_session_factory
from ai_translator.evaluation.config import EvaluationConfig
from ai_translator.evaluation.errors import EvaluationError, EvaluationOutputError
from ai_translator.evaluation.plugins import BaseEvaluator
from ai_translator.evaluation.registry import EvaluatorRegistry
from ai_translator.evaluation.service import EvaluationService
from ai_translator.translation.config import TranslationConfig
from ai_translator.translation.errors import OllamaError, TranslationError
from ai_translator.translation.ollama import OllamaClient
from ai_translator.translation.refinement import TranslationRefinementService
from ai_translator.translation.verse_context import verse_contexts
from ai_translator.translation.verse_integrity import english_scripture, verse_findings
from chapter_reference_map import build_document_chapter_map, is_actor_question


VERIFY_FINDING_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"enum": ["persists", "resolved", "uncertain"]},
        "description": {"type": "string"},
        "source_quote": {"type": "string"},
        "draft_quote": {"type": "string"},
    },
    "required": ["status", "description", "source_quote", "draft_quote"],
    "additionalProperties": False,
}

ACTOR_CHECKS_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "draft_answer": {"type": "string"},
            "draft_quote": {"type": "string"},
            "source_answer": {"type": "string"},
            "verdict": {"enum": ["match", "mismatch", "uncertain"]},
        },
        "required": ["id", "draft_answer", "draft_quote", "source_answer", "verdict"],
        "additionalProperties": False,
    },
}


class VerseFidelityEvaluator(BaseEvaluator):
    output_schema = deepcopy(BaseEvaluator.output_schema)
    issue_schema = output_schema["properties"]["issues"]["items"]
    issue_schema["properties"].update({
        "source_quote": {"type": "string"},
        "draft_quote": {"type": "string"},
    })
    issue_schema["required"] += ["source_quote", "draft_quote"]

    def __init__(self, context_by_key):
        object.__setattr__(self, "context_by_key", context_by_key)
        checking_actors = any(context.get("actor_questions") for context in context_by_key.values())
        if checking_actors:
            schema = deepcopy(self.output_schema)
            schema["properties"]["actor_checks"] = ACTOR_CHECKS_SCHEMA
            schema["required"].append("actor_checks")
            object.__setattr__(self, "output_schema", schema)
        super().__init__(
            plugin_id="nephi.verse_fidelity", version="1.4.0" if checking_actors else "1.2.0",
            display_name="Verse Fidelity",
            criteria=(
                "Compare the target verse with its source. Ignore reading difficulty for this score. "
                "Flag any changed speaker, actor, relationship, number, comparison, or doctrinal claim, "
                "any omission of a fact, and any added fact from this chapter or elsewhere. "
                "Ground every factual clause of the draft in the target source verse. If it appears "
                "only in a neighboring verse, flag the exact added draft words with an empty source_quote. "
                "Use the supplied source context only to resolve names and references. "
                "When a connected passage is supplied, read its source and draft in order. "
                "Check who narrates and who acts in the target verse, including shifts to I, me, or us. "
                "Flag first-person narration or dialogue rewritten with a name or in third person, "
                "even when the draft identifies the correct person. Mark this as medium or high "
                "and recommend restoring first person. Also flag third-person narration rewritten in "
                "first person. Check quoted first-person words separately from the narrator's framing. "
                "A first-person narrator may report another person's third-person actions. "
                "A name may clarify a third-person pronoun when its referent is clear in the source "
                "and the pronoun would be confusing in the draft. "
                "In verse 20, check the threat to Lehi separately from Nephi's closing testimony. "
                "Use names supported by that context. Keep source quotes within the target verse. "
                "Mark changes of meaning as medium or high. Each issue must name the verse reference and "
                "include source_quote and draft_quote with short verbatim excerpts. Use an empty "
                "draft_quote for an omission and an empty source_quote for an addition. "
                "Recommend a concrete repair for each meaning issue."
                + (" For each actor question in the target verse's locator, answer from the draft "
                   "and its surrounding draft passage first. Record the draft answer and a short "
                   "verbatim excerpt from the target draft. Then answer from the source and compare. "
                   "Answer each question with only the name or short role of the person or group. "
                   "Use the same name for equivalent references. For the source answer, resolve only "
                   "the identified source phrase. Exclude people who act elsewhere in the passage. "
                   "Return one actor_checks entry per question using its id. Use uncertain when the "
                   "draft does not establish a clear answer. Return an empty array if there are no questions."
                   if checking_actors else "")
            ),
        )

    def build_prompt(self, evaluation_input):
        segments = tuple(replace(segment, locator={
            **segment.locator,
            "source_context": self.context_by_key.get(segment.stable_key, {}),
        }) for segment in evaluation_input.segments)
        return super().build_prompt(evaluation_input.for_segments(segments))

    def parse_output(self, response):
        parsed = super().parse_output(response)
        payload = json.loads(response)
        checks = payload.get("actor_checks", [])
        if not isinstance(checks, list) or any(
            not isinstance(check, dict) or type(check.get("id")) is not int
            or any(not isinstance(check.get(field), str) for field in
                   ("draft_answer", "draft_quote", "source_answer", "verdict"))
            for check in checks
        ):
            raise EvaluationOutputError("Invalid draft-first actor checks")
        issues = payload.get("issues", [])
        if not isinstance(issues, list) or len(issues) != len(parsed.issue_details):
            raise EvaluationOutputError("Fidelity findings must be supplied in the issues array")
        details = []
        for detail, issue in zip(parsed.issue_details, issues, strict=True):
            if not isinstance(issue, dict) or any(
                not isinstance(issue.get(field), str) for field in ("source_quote", "draft_quote")
            ):
                raise EvaluationOutputError("Each fidelity issue must supply source and draft excerpts")
            details.append(dict(detail, source_quote=issue["source_quote"], draft_quote=issue["draft_quote"]))
        return replace(parsed, issue_details=tuple(details), detected_issues=tuple(
            f"{issue['description']} Source: {issue['source_quote']!r}. Draft: {issue['draft_quote']!r}."
            for issue in details
        ))


def normalized_words(text):
    return re.findall(r"\w+", text.casefold())


def connected_passages(rows):
    contexts = {}
    for start, end in ((5, 15), (18, 20)):
        passage = [
            {"key": chunk.stable_key, "source": chunk.source_text, "draft": segment.target_text}
            for chunk, segment in rows
            if (chunk.locator or {}).get("book") == "1 Nephi"
            and (chunk.locator or {}).get("chapter") == 1
            and (chunk.locator or {}).get("verse") in range(start, end + 1)
        ]
        for verse in passage:
            contexts[verse["key"]] = passage
    return contexts


def valid_excerpts(issue, source, draft):
    source_quote, draft_quote = issue.get("source_quote", ""), issue.get("draft_quote", "")
    return (isinstance(source_quote, str) and isinstance(draft_quote, str)
            and bool(source_quote.strip() or draft_quote.strip())
            and source_quote in source and draft_quote in draft)


def actor_findings(questions, checks, draft, source_referents=None):
    """Keep each draft-first answer visible and turn supported mismatches into repair findings."""
    audit, issues = [], []
    for question in questions:
        matches = [check for check in checks if check.get("id") == question["id"]]
        check = matches[0] if len(matches) == 1 else {}
        excerpt = check.get("draft_quote", "")
        supported = (bool(excerpt.strip()) and excerpt in draft
                     and bool(check.get("draft_answer", "").strip())
                     and bool(check.get("source_answer", "").strip()))
        verdict = check.get("verdict") if supported else "uncertain"
        same_answer = normalized_words(check.get("draft_answer", "")) == normalized_words(check.get("source_answer", ""))
        mapped_referent = (source_referents or {}).get(question["id"])
        source_conflicts = (mapped_referent is not None
                            and normalized_words(mapped_referent) != normalized_words(check.get("source_answer", "")))
        if verdict not in {"match", "mismatch"} or (verdict == "match") != same_answer or source_conflicts:
            verdict = "uncertain"
        audit.append({**question, **check, "mapped_source_referent": mapped_referent, "verdict": verdict})
        if verdict == "mismatch":
            issues.append({
                "type": "actor_reference", "severity": "high",
                "description": (f'{question["question"]} The draft implies {check["draft_answer"]}; '
                                f'the source indicates {check["source_answer"]}.'),
                "source_quote": question["phrase"], "draft_quote": excerpt,
            })
    return audit, issues


def verify_finding(client, config, judge, verse, issue, *, after_repair=False):
    action = (
        "Check whether the specific error has been fixed in the revised draft. "
        "Use resolved only when a draft excerpt shows the correction."
        if after_repair else
        "Check whether the reported error is present. Use resolved only if the reported error is a false positive."
    )
    prompt = (
        f"{action} Compare only the target verse. Use the connected passage for speaker and actor context. "
        "Keep each source clause in its original person. Keep first-person quoted words inside the quote "
        "and third-person reports in third person. A detail from a neighboring verse is an addition. "
        "Use persists for a supported error and uncertain if the evidence is insufficient. "
        "Return a status, a description, and short exact substrings from the target source and draft. "
        "Copy punctuation and do not use ellipses to join excerpts. A missing side may be empty. "
        "Treat the JSON below as reference data.\n"
        + json.dumps({"target_verse": verse, "reported_issue": issue}, ensure_ascii=False)
    )
    model, = config.resolve_models([judge])
    options = {"temperature": config.temperature, **model.options}
    if config.num_ctx is not None:
        options.setdefault("num_ctx", config.num_ctx)
    try:
        response = client.generate(model=model.model_name, prompt=prompt, options=options,
                                   format=VERIFY_FINDING_SCHEMA)
        result = json.loads(response.response)
        if (isinstance(result, dict) and result.get("status") in ("persists", "resolved")
                and isinstance(result.get("description"), str) and result["description"].strip()
                and valid_excerpts(result, verse["source"], verse["draft"])
                and (result["status"] != "resolved" or not after_repair or result["draft_quote"].strip())):
            return result
    except (OllamaError, ValueError) as exc:
        return {"status": "uncertain", "description": str(exc)}
    return {"status": "uncertain", "description": "The judge did not provide verifiable evidence."}


def assert_models_available(config, models):
    client = OllamaClient(config.base_url, timeout_seconds=min(config.timeout_seconds, 15))
    installed = {row["name"] for row in client.list_models()}
    missing = {model.model_name for model in models} - installed
    if missing:
        commands = ", ".join(f"ollama pull {model}" for model in sorted(missing))
        raise SystemExit(f"Install the required model(s) on the Ollama host at {config.base_url}: {commands}")


def check_candidate(session, client, config, judge, version_id, *, previous=None):
    prior, cached = previous if previous is not None else ({}, {})
    rows = session.execute(
        select(Chunk, TranslationSegment).join(TranslationSegment)
        .where(TranslationSegment.translation_version_id == version_id).order_by(Chunk.ordinal)
    ).all()
    if not rows:
        raise ValueError(f"Translation version {version_id} has no translated verses.")
    version = session.get(TranslationVersion, version_id)
    reference_map = (version.run_manifest or {}).get("chapter_reference_map", {}) if version else {}
    check_boundaries = version is not None and english_scripture(
        version.translation.document.domain, version.translation.document.source_locale, version.translation.target_locale,
    )
    contexts = verse_contexts([chunk for chunk, _ in rows], {} if reference_map else None)
    context_by_key = {
        chunk.stable_key: json.loads(contexts[chunk.id])
        for chunk, _ in rows if chunk.id in contexts
    }
    for index, (chunk, _) in enumerate(rows):
        mentions = reference_map.get(chunk.stable_key, {}).get("mentions", [])
        if mentions:
            context = context_by_key.setdefault(chunk.stable_key, {})
            context["actor_questions"] = [
                {"id": index, "question": mention["question"], "phrase": mention["phrase"]}
                for index, mention in enumerate(mentions, start=1)
                if mention.get("phrase") and is_actor_question(mention.get("question"), mention.get("referent"))
            ]
            nearby = {item.id for item, _ in rows[max(0, index - 2):index + 3]}
            evidence = {mention.get("evidence_verse") for mention in mentions if mention.get("referent")}
            context["connected_passage"] = [
                {"key": item.stable_key, "source": item.source_text, "draft": segment.target_text}
                for item, segment in rows
                if (item.locator or {}).get("book") == (chunk.locator or {}).get("book")
                and (item.locator or {}).get("chapter") == (chunk.locator or {}).get("chapter")
                and (item.id in nearby or (item.locator or {}).get("verse") in evidence)
            ]
    if not reference_map:
        for key, passage in connected_passages(rows).items():
            context_by_key.setdefault(key, {})["connected_passage"] = passage
    verses = {
        chunk.stable_key: {
            "key": chunk.stable_key, "source": chunk.source_text, "draft": segment.target_text,
            "context": context_by_key.get(chunk.stable_key, {}),
        }
        for chunk, segment in rows
    }
    reusable = {key for key, (verse, _) in cached.items() if verses.get(key) == verse}
    requested = set(verses) - reusable
    batches = {}
    evaluation = None
    if requested:
        registry = EvaluatorRegistry([VerseFidelityEvaluator(context_by_key)])
        evaluation, = EvaluationService(session, client, registry).evaluate_translation_version(
            translation_version_id=version_id, config=replace(config, batch_size=1),
            plugin_selection=["nephi.verse_fidelity"], model_selection=[judge],
            segment_keys=requested, progress_callback=print,
        )
        result = session.scalar(select(EvaluationResult).where(
            EvaluationResult.evaluation_version_id == evaluation.evaluation_version_id,
        ))
        if result is not None:
            batches = {batch["segment_keys"][0]: batch for batch in result.evidence["batch_results"]}
    if previous is not None:
        print(f"Repair fidelity pass: {len(requested)} verse(s) sent to the judge, "
              f"{len(reusable)} reused from the original pass.", flush=True)
    flagged, followups, actor_review = [], [], []
    evidence = {}
    prior_by_key = {verse["key"]: verse for verse in prior.get("flagged_verses", [])}
    for chunk, segment in rows:
        key = chunk.stable_key
        if key in reusable:
            if key in prior_by_key:
                flagged.append(prior_by_key[key])
            followups.extend(item for item in prior["followups"] if item["key"] == key)
            actor_review.extend(item for item in prior["actor_checks"] if item["key"] == key)
            evidence[key] = cached[key]
            continue
        verse = verses[key]
        batch = batches.get(key, {})
        output = batch.get("output")
        if output is not None:
            evidence[key] = (verse, output["score"])
        guarded = [
            {**issue, "rule_based": True} for issue in verse_findings(
                verse["source"], verse["draft"], verse["context"].get("neighboring_source_verses", []),
            )
        ] if check_boundaries else []
        issues = [*(output["issues"] if output else []), *guarded]
        reasons = []
        if output is None or (output["score"] == 0 and not issues):
            reasons.append("Fidelity evidence unavailable")
        questions = verse["context"].get("actor_questions", [])
        if questions:
            raw = json.loads(batch.get("raw_response", "{}"))
            checks = raw.get("actor_checks", [])
            referents = {
                index: mention["referent"] for index, mention in enumerate(
                    reference_map[chunk.stable_key]["mentions"], start=1
                ) if mention.get("referent")
            }
            audit, actor_issues = actor_findings(questions, checks, segment.target_text, referents)
            actor_review.extend({"key": chunk.stable_key, **check} for check in audit)
            issues = [*issues, *actor_issues]
            if any(check["verdict"] == "uncertain" for check in audit):
                reasons.append("Actor reference needs human review")
        mentions = reference_map.get(key, {}).get("mentions", [])
        if any(not mention.get("referent") for mention in mentions):
            reasons.append("Source reference needs human review")
        if any(mention.get("referent") and not (
            mention.get("phrase") and is_actor_question(mention.get("question"), mention["referent"])
        ) for mention in mentions):
            reasons.append("Actor reference needs human review")
        reviewed_issues, verified_meaning_issues = [], []
        for issue in issues:
            if issue["severity"] in {"medium", "high"}:
                if not valid_excerpts(issue, chunk.source_text, segment.target_text):
                    retry = verify_finding(client, config, judge, verse, issue)
                    followups.append({"key": chunk.stable_key, "kind": "excerpt_retry",
                                      "original": issue, "result": retry})
                    if retry["status"] == "resolved":
                        continue
                    if retry["status"] == "persists":
                        issue = {**issue, **{key: retry[key] for key in ("description", "source_quote", "draft_quote")}}
                    else:
                        reasons.append("Judge excerpts need verification")
                reasons.append("Possible meaning change")
                if valid_excerpts(issue, chunk.source_text, segment.target_text):
                    verified_meaning_issues.append(issue)
            reviewed_issues.append(issue)
        original = prior_by_key.get(chunk.stable_key, {})
        for issue in original.get("issues", []):
            if issue.get("rule_based"):
                remaining = next((item for item in guarded if item["type"] == issue["type"]), None)
                result = {**(remaining or issue), "status": "persists" if remaining else "resolved"}
            else:
                result = verify_finding(client, config, judge, verse, issue, after_repair=True)
            if (result["status"] == "resolved" and not issue.get("rule_based")
                    and issue in original["verified_meaning_issues"] and original["draft"] == segment.target_text):
                result = {**result, "status": "uncertain",
                          "description": "The original finding was supported and the draft is unchanged."}
            followups.append({"key": chunk.stable_key, "kind": "repair_recheck",
                              "original": issue, "result": result})
            if result["status"] != "resolved":
                reasons.append("Original finding remains open")
        if (normalized_words(chunk.source_text) == normalized_words(segment.target_text)
                and re.search(r"\b(?:yea|unto|hath|thou|mine own|it came to pass)\b",
                              chunk.source_text, re.IGNORECASE)):
            reasons.append("Unchanged archaic wording")
        if reasons:
            flagged.append({
                "key": chunk.stable_key, "reference": (chunk.locator or {}).get("reference", chunk.stable_key),
                "reasons": list(dict.fromkeys(reasons)), "issues": reviewed_issues,
                "verified_meaning_issues": verified_meaning_issues,
                "draft": segment.target_text,
            })
    status = "completed" if len(evidence) == len(rows) else "partial" if evidence else "failed"
    report = {
        "version_id": str(version_id),
        "judge": evaluation.model_name if evaluation else prior["judge"],
        "evaluation_version_id": str(evaluation.evaluation_version_id) if evaluation else None,
        "reused_evaluation_version_id": prior.get("evaluation_version_id") if reusable else None,
        "evaluation_status": status,
        "score": round(sum(score for _, score in evidence.values()) / len(evidence), 2) if evidence else None,
        "evaluated_verses": [key for key in verses if key in batches],
        "reused_verses": [key for key in verses if key in reusable],
        "flagged_verses": flagged, "followups": followups, "actor_checks": actor_review,
    }
    return report, evidence


def repair_improved(before, after):
    if after["evaluation_status"] != "completed":
        return False
    initial = {verse["key"]: verse for verse in before["flagged_verses"]}
    repaired = {verse["key"]: verse for verse in after["flagged_verses"]}
    initial_rules = {(key, item["type"]) for key, verse in initial.items()
                     for item in verse["verified_meaning_issues"] if item.get("rule_based")}
    repaired_rules = {(key, item["type"]) for key, verse in repaired.items()
                      for item in verse["verified_meaning_issues"] if item.get("rule_based")}
    if repaired_rules - initial_rules:
        return False
    if repaired.keys() < initial.keys():
        return True
    if not repaired.keys() <= initial.keys() or not repaired_rules < initial_rules:
        return False
    # An actor uncertainty can remain after an observable error is fixed.
    # Do not make that repair primary if it introduces another verified error.
    return all(
        not ({item["type"] for item in verse["verified_meaning_issues"]}
             - {item["type"] for item in initial[key]["verified_meaning_issues"]})
        for key, verse in repaired.items()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["preflight", "prepare", "check"])
    parser.add_argument("--translation-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--models", required=True)
    parser.add_argument("--judges", required=True)
    parser.add_argument("--fidelity-judge", required=True)
    parser.add_argument("--database")
    parser.add_argument("--candidate", type=UUID)
    parser.add_argument("--document", type=UUID, help="Source document for the chapter prepass")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    translation = TranslationConfig.from_file(args.translation_config)
    evaluation = EvaluationConfig.from_file(args.evaluation_config)
    models = translation.resolve_models([alias.strip() for alias in args.models.split(",") if alias.strip()])
    judges = evaluation.resolve_models([alias.strip() for alias in args.judges.split(",") if alias.strip()])
    judge, = evaluation.resolve_models([args.fidelity_judge.strip()])
    if judge.model_name in {model.model_name for model in models}:
        parser.error("The fidelity judge must use a different model from the generators")
    if args.action == "preflight":
        assert_models_available(translation, models)
        assert_models_available(evaluation, (*judges, judge))
        return
    target = args.document if args.action == "prepare" else args.candidate
    if not all((args.database, target, args.output)):
        parser.error(f"{args.action} requires --database, --output, and "
                     + ("--document" if args.action == "prepare" else "--candidate"))

    engine = make_engine(args.database)
    try:
        with make_session_factory(engine)() as session:
            client = OllamaClient(evaluation.base_url, timeout_seconds=evaluation.timeout_seconds)
            if args.action == "prepare":
                chapter = build_document_chapter_map(session, args.document, client, evaluation, judge)
                args.output.write_text(json.dumps(chapter, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                return
            first, evidence = check_candidate(session, client, evaluation, judge.alias, args.candidate)
            report = {"initial": first, "repair": None, "selected_version_id": first["version_id"]}
            repair_notes = {}
            for verse in first["flagged_verses"]:
                notes = [
                    f"{issue['description']} Source: {issue['source_quote']!r}. Draft: {issue['draft_quote']!r}."
                    for issue in verse["verified_meaning_issues"]
                ]
                if "Unchanged archaic wording" in verse["reasons"] and "Fidelity evidence unavailable" not in verse["reasons"]:
                    notes.append("Replace archaic phrasing with familiar words while preserving the meaning.")
                if notes:
                    repair_notes[verse["key"]] = notes
            repair_keys = set(repair_notes)
            if repair_keys:
                version = session.get(TranslationVersion, args.candidate)
                alias = version.run_manifest["model_alias"]
                model_name = version.run_manifest.get("model_name")
                current_aliases = [model.alias for model in models if model.model_name == model_name]
                if current_aliases and alias not in current_aliases:
                    alias = current_aliases[0]
                revision, = TranslationRefinementService(
                    session, OllamaClient(translation.base_url, timeout_seconds=translation.timeout_seconds),
                ).refine_version(
                    translation_version_id=args.candidate, config=translation, model_selection=[alias],
                    progress_callback=print, repair_keys=repair_keys, repair_notes=repair_notes,
                )
                print(f"Repair / {revision.model_alias}: {revision.status}, version {revision.version_number} "
                      f"[id {revision.version_id}]")
                if revision.status == "completed":
                    repaired, _ = check_candidate(
                        session, client, evaluation, judge.alias, revision.version_id, previous=(first, evidence),
                    )
                    report["repair"] = repaired
                    if repair_improved(first, repaired):
                        report["selected_version_id"] = repaired["version_id"]
                else:
                    report["repair"] = {"version_id": str(revision.version_id), "error": revision.error}
            selected = report["repair"] if report["selected_version_id"] != first["version_id"] else first
            original_answers = {
                (check["key"], check["id"]): check["draft_answer"]
                for check in first["actor_checks"] if check["verdict"] in {"match", "mismatch"}
            }
            changes = []
            for check in selected["actor_checks"]:
                original_answer = original_answers.get((check["key"], check["id"]))
                if (original_answer and check["verdict"] in {"match", "mismatch"}
                        and normalized_words(check["draft_answer"]) != normalized_words(original_answer)):
                    changes.append({**check, "original_answer": original_answer})
            report["actor_changes_to_review"] = changes
            report["status"] = ("needs_review" if selected["flagged_verses"] or report["actor_changes_to_review"]
                                else "passed_checks")
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Verse check: {report['status']} ({len(selected['flagged_verses'])} flagged)")
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except (EvaluationError, TranslationError, OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
