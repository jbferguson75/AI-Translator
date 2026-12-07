import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select, event
from sqlalchemy.orm import Session

from ai_translator.db.base import Base
from ai_translator.db.models import (
    Chunk, Document, EvaluationResult, Glossary, GlossaryEntry, ModelRun, Project,
    PromptVersion, Translation, TranslationMemory, TranslationSegment,
    TranslationVersion,
)
from ai_translator.evaluation.config import EvaluationConfig, EvaluatorModel
from ai_translator.evaluation.service import EvaluationService
from ai_translator.translation.config import ModelConfig, TranslationConfig
from ai_translator.translation.errors import OllamaError, TranslationConfigurationError
from ai_translator.translation.ollama import Generation, OllamaClient
from ai_translator.translation.reporting import comparison_report
from ai_translator.translation.service import TranslationService


@pytest.fixture
def translation_db():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    session = Session(engine, expire_on_commit=False)
    project = Project(name="Translation Tests", default_source_locale="en")
    session.add(project)
    session.flush()
    document = Document(project_id=project.id, title="Source", domain="scripture",
                        source_locale="en", source_hash="a" * 64,
                        source_text='{"immutable":"source"}', source_format="scripture-json-v1")
    session.add(document)
    session.flush()
    chunk = Chunk(document_id=document.id, stable_key="1:1:1", ordinal=1,
                  source_text="  In the beginning  ", source_hash="b" * 64,
                  locator={"reference": "Book 1:1", "book": "1 Nephi", "chapter": 1, "verse": 1})
    session.add(chunk)
    session.commit()
    yield session, project, document, chunk
    session.close()
    engine.dispose()


def make_config(*, prompt_file: Path | None = None, target_locale="es",
                task_kind="translation", target_reading_level=None):
    models = {
        "qwen": ModelConfig("qwen", "qwen3:8b", {"temperature": 0.1}),
        "mistral": ModelConfig("mistral", "mistral:latest"),
        "gemma": ModelConfig("gemma", "gemma3:4b"),
    }
    return TranslationConfig(
        base_url="http://localhost:11434", timeout_seconds=1,
        candidate_models=("qwen", "mistral", "gemma"), models=models,
        target_locale=target_locale, task_kind=task_kind,
        target_reading_level=target_reading_level,
        temperature=0.2, prompt_file=prompt_file,
    )


class FakeOllama:
    base_url = "http://localhost:11434"

    def __init__(self, *, fail_model: str | None = None):
        self.fail_model = fail_model
        self.prompts = []

    def list_models(self):
        return [{"name": "qwen3:8b", "digest": "sha-qwen"},
                {"name": "mistral:latest", "digest": "sha-mistral"},
                {"name": "gemma3:4b", "digest": "sha-gemma"}]

    def generate(self, *, model, prompt, options=None):
        self.prompts.append((model, prompt, options))
        if model == self.fail_model:
            raise OllamaError("model unavailable")
        return Generation(model, f"{model} translation", "2026-11-23T00:00:00Z", 100, 12, 5)


def test_evaluation_saves_later_batch_after_invalid_output(translation_db):
    session, _project, document, _chunk = translation_db
    session.add(Chunk(document_id=document.id, stable_key="1:1:2", ordinal=2,
                      source_text="The next verse.", source_hash="c" * 64))
    session.commit()
    version = TranslationService(session, FakeOllama()).translate_document(
        document_id=document.id, target_locale="es", config=make_config(), model_selection=["qwen"],
    )[0]

    class EvaluatorClient(FakeOllama):
        def generate(self, *, model, prompt, options=None, format=None):
            assert format["required"] == [
                "score", "confidence", "reasoning", "strengths", "issues", "recommendations",
            ]
            assert format["properties"]["score"]["maximum"] == 100
            assert format["properties"]["confidence"]["maximum"] == 1
            response = json.dumps({
                "score": 85,
                "confidence": 80 if "1:1:1" in prompt else 0.8,
                "reasoning": "Meaning is mostly preserved.",
                "strengths": [],
                "issues": [],
                "recommendations": [],
            })
            return Generation(model, response, None, None, None, None)

    client = EvaluatorClient()
    config = EvaluationConfig(
        base_url=client.base_url, timeout_seconds=1,
        evaluator_models={"qwen": EvaluatorModel("qwen", "qwen3:8b")},
        candidate_models=("qwen",), plugin_ids=("fidelity",), batch_size=1,
    )
    candidate, = EvaluationService(session, client).evaluate_translation_version(
        translation_version_id=version.version_id, config=config,
    )

    assert candidate.status == "partial"
    assert "1:1:1" in candidate.error
    assert "confidence" in candidate.error
    assert candidate.score == 85
    result = session.scalar(select(EvaluationResult))
    assert result.scope_key == "partial"
    assert result.evidence["segment_keys"] == ["1:1:2"]
    assert result.evidence["batch_results"][0]["segment_keys"] == ["1:1:2"]


def test_repair_rechecks_changed_verse_and_cited_context(translation_db, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from nephi_chapter1_quality import check_candidate

    session, _project, document, chunk = translation_db
    for number in range(2, 7):
        session.add(Chunk(
            document_id=document.id, stable_key=f"1:1:{number}", ordinal=number,
            source_text=f"Source for verse {number}.", source_hash=str(number) * 64,
            locator={**chunk.locator, "reference": f"1 Nephi 1:{number}", "verse": number},
        ))
    session.commit()

    class Writer(FakeOllama):
        def generate(self, *, model, prompt, options=None):
            text = ("Repaired wording." if model == "gemma3:4b" and "Source for verse 6." in prompt
                    and '"verse": 6' in prompt else "Draft wording.")
            return Generation(model, text, None, None, None, None)

    reference_map = {"1:1:2": {"mentions": [
        {"phrase": "verse", "referent": "Lehi", "evidence_verse": 6, "question": "Who spoke?"},
        {"phrase": "verse", "referent": "Lehi", "evidence_verse": 2, "question": "What happened?"},
        {"phrase": "verse", "referent": "Lehi", "evidence_verse": 2, "question": "Who saw Lehi?"},
    ]}}
    versions = TranslationService(session, Writer()).translate_document(
        document_id=document.id, target_locale="es", config=make_config(),
        model_selection=["mistral", "gemma"], chapter_reference_map=reference_map,
    )

    class Judge(FakeOllama):
        def generate(self, *, model, prompt, options=None, format=None):
            self.prompts.append(prompt)
            verse = json.loads(prompt.rsplit("Segments (JSON data):\n", 1)[-1])[0]
            number = int(verse["key"][-1])
            questions = verse["locator"]["source_context"].get("actor_questions", [])
            assert [question["question"] for question in questions] == (["Who spoke?"] if number == 2 else [])
            issues = [{
                "type": "omission", "severity": "medium", "description": "A fact is missing.",
                "source_quote": verse["source"], "draft_quote": "",
            }] if number == 5 else []
            return Generation(model, json.dumps({
                "score": number * 10, "confidence": 0.8, "reasoning": "Compared.",
                "issues": issues, "actor_checks": [{
                    "id": 1, "draft_answer": "Lehi", "source_answer": "Lehi",
                    "draft_quote": "Draft wording.", "verdict": "match",
                }] if questions else [],
            }), None, None, None, None)

    judge = Judge()
    config = EvaluationConfig(
        base_url=judge.base_url, timeout_seconds=1,
        evaluator_models={"qwen": EvaluatorModel("qwen", "qwen3:8b")},
        candidate_models=("qwen",), plugin_ids=("fidelity",), batch_size=1,
    )
    first = check_candidate(session, judge, config, "qwen", versions[0].version_id)
    initial, _ = first
    assert len(judge.prompts) == 6
    assert initial["evaluation_status"] == "completed"
    assert initial["actor_checks"][0]["verdict"] == "match"
    assert [verse["key"] for verse in initial["flagged_verses"]] == ["1:1:2", "1:1:5"]

    judge.prompts.clear()
    repaired, _ = check_candidate(session, judge, config, "qwen", versions[1].version_id, previous=first)
    assert len(judge.prompts) == 2
    assert repaired["evaluated_verses"] == ["1:1:2", "1:1:6"]
    assert repaired["reused_verses"] == ["1:1:1", "1:1:3", "1:1:4", "1:1:5"]
    assert repaired["evaluation_status"] == "completed"
    assert repaired["score"] == initial["score"] == 35
    assert repaired["flagged_verses"] == initial["flagged_verses"]
    result = session.scalar(select(EvaluationResult).where(
        EvaluationResult.evaluation_version_id == UUID(repaired["evaluation_version_id"]),
    ))
    assert result.scope_key == "partial"
    assert result.evidence["segment_keys"] == repaired["evaluated_verses"]

    judge.prompts.clear()
    unchanged, _ = check_candidate(session, judge, config, "qwen", versions[0].version_id, previous=first)
    assert judge.prompts == []
    assert unchanged["evaluation_version_id"] is None
    assert unchanged["reused_evaluation_version_id"] == initial["evaluation_version_id"]
    assert unchanged["flagged_verses"] == initial["flagged_verses"]


def test_scripture_evaluation_respects_explicit_plugins(translation_db):
    pytest.importorskip("scripture_plugin")
    from ai_translator.interfaces.cli import _evaluation_registry_for_version

    session, _project, document, _chunk = translation_db
    version, = TranslationService(session, FakeOllama()).translate_document(
        document_id=document.id, target_locale="es", config=make_config(), model_selection=["mistral"],
    )
    config = EvaluationConfig(
        base_url=FakeOllama.base_url, timeout_seconds=1, evaluator_models={},
        candidate_models=(), plugin_ids=("fidelity", "readability"),
    )
    registry, selected = _evaluation_registry_for_version(
        session, version.version_id, ["fidelity"], config,
    )
    assert "scripture.author_voice" in registry.ids()
    assert selected == ["fidelity"]
    _, defaults = _evaluation_registry_for_version(session, version.version_id, None, config)
    assert defaults == ["fidelity", "readability", *(
        plugin for plugin in registry.ids() if plugin.startswith("scripture.")
    )]


def test_comparison_shows_each_judge_and_scores_shared_evidence(translation_db):
    session, _project, document, _chunk = translation_db
    first, second = TranslationService(session, FakeOllama()).translate_document(
        document_id=document.id, target_locale="es", config=make_config(),
        model_selection=["qwen", "gemma"],
    )

    class EvaluatorClient(FakeOllama):
        def generate(self, *, model, prompt, options=None, format=None):
            return Generation(model, json.dumps({
                "score": 60 if model == "qwen3:8b" else 100,
                "confidence": 0.9, "reasoning": "Test evaluation.",
            }), None, None, None, None)

    client = EvaluatorClient()
    config = EvaluationConfig(
        base_url=client.base_url, timeout_seconds=1,
        evaluator_models={alias: EvaluatorModel(alias, name) for alias, name in [
            ("qwen", "qwen3:8b"), ("gemma", "gemma3:4b"),
        ]},
        candidate_models=("qwen", "gemma"), plugin_ids=("fidelity",),
    )
    service = EvaluationService(session, client)
    service.evaluate_translation_version(translation_version_id=first.version_id, config=config)
    service.evaluate_translation_version(translation_version_id=second.version_id, config=config,
                                          model_selection=["qwen"])
    a, b = comparison_report(session, [first.version_id, second.version_id])["candidates"]
    assert {item["judge"] for item in a["evaluations"]["fidelity"]} == {"qwen3:8b", "gemma3:4b"}
    assert a["categories"]["fidelity"]["judges"] == ["qwen3:8b"]
    assert a["overall_score"] == b["overall_score"] == 60


def test_speaker_map_uses_prior_source_cues_and_keeps_quotation_boundaries(monkeypatch):
    pytest.importorskip("scripture_plugin")
    from scripture_plugin.metadata import ScriptureMetadata

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from speaker_voice_map import REVIEW_MESSAGE, alias_patterns, build_speaker_map, names_possible_speaker

    rows = [
        ("8:2:39", 2, "King Benjamin spoke to the people, saying: Listen to my words."),
        *[(f"8:2:{number}", 2, "These are my words.") for number in range(40, 47)],
        ("8:3:1", 3, "And now I speak to you. He paused before he continued."),
        ("8:3:2", 3, "And he said to them: Hear my words. The people replied."),
        ("8:3:3", 3, "The crowd murmured about King Benjamin."),
    ]
    profile = ScriptureMetadata.load().speakers
    assert not names_possible_speaker("The Lord said unto Isaiah:", alias_patterns(profile)["Isaiah"])
    result = {"spans": [{
        "speaker": "King Benjamin", "start_key": "8:3:2", "end_key": "8:3:2",
        "start_quote": "Hear my", "end_quote": "my words.",
        "cue_key": "8:2:39",
    }], "uncertain_keys": ["8:3:1"]}

    class Judge(FakeOllama):
        def generate(self, *, model, prompt, options=None, format=None):
            assert "8:2:39" in prompt
            assert "8:2:39" in format["properties"]["spans"]["items"]["properties"]["cue_key"]["enum"]
            return Generation(model, json.dumps(result), None, None, None, None)

    config = EvaluationConfig(
        base_url=Judge.base_url, timeout_seconds=1, evaluator_models={}, candidate_models=(), plugin_ids=(),
    )
    judge = EvaluatorModel("qwen", "qwen3:8b")
    entries = build_speaker_map(rows, 3, profile, Judge(), config, judge)
    assert entries["8:3:1"] == {"speaker_warning": REVIEW_MESSAGE}
    assert entries["8:3:2"]["speaker_spans"][0]["source_span"] == "Hear my words."
    assert "8:3:3" not in entries
    # Even a model response covering the whole verse keeps the named speech only.
    rows[9] = ("8:3:2", 3, "King Benjamin said to them: Hear my words.")
    result["spans"][0].update(start_quote="King Benjamin", end_quote="my words.")
    entries = build_speaker_map(rows, 3, profile, Judge(), config, judge)
    assert entries["8:3:2"]["speaker_spans"][0]["source_span"] == "Hear my words."
    result["spans"][0]["end_quote"] = '"'
    entries = build_speaker_map(rows, 3, profile, Judge(), config, judge)
    assert entries["8:3:2"]["speaker_spans"][0]["source_span"] == "Hear my words."
    rows[9] = ("8:3:2", 3, "The angel said unto King Benjamin: Hear my words.")
    entries = build_speaker_map(rows, 3, profile, Judge(), config, judge)
    assert entries["8:3:2"] == {"speaker_warning": REVIEW_MESSAGE}
    result["spans"][0]["cue_key"] = "8:3:1"
    entries = build_speaker_map(rows, 3, profile, Judge(), config, judge)
    assert entries["8:3:2"] == {"speaker_warning": REVIEW_MESSAGE}


def test_speaker_notes_reach_writers_and_existing_voice_evaluator(translation_db):
    pytest.importorskip("scripture_plugin")
    from ai_translator.translation.refinement import TranslationRefinementService
    from scripture_plugin.evaluators import AuthorVoiceEvaluator

    session, _project, document, chunk = translation_db
    reference_map = {chunk.stable_key: {"speaker_spans": [
        {"speaker": "Isaiah", "source_span": "In the beginning", "voice_note": "Preserve parallel lines."},
    ]}}
    writer = FakeOllama()
    config = make_config()
    originals = TranslationService(session, writer).translate_document(
        document_id=document.id, target_locale="es", config=config,
        model_selection=["mistral", "gemma"], chapter_reference_map=reference_map,
    )

    class Judge(FakeOllama):
        def generate(self, *, model, prompt, options=None, format=None):
            self.prompts.append(prompt)
            return Generation(model, json.dumps({
                "score": 90, "confidence": 1, "reasoning": "Test evaluation.",
            }), None, None, None, None)

    judge = Judge()
    evaluation = EvaluationConfig(
        base_url=judge.base_url, timeout_seconds=1,
        evaluator_models={"qwen": EvaluatorModel("qwen", "qwen3:8b")},
        candidate_models=("qwen",), plugin_ids=("fidelity",),
    )
    service = EvaluationService(session, judge)
    for version in originals:
        service.evaluate_translation_version(translation_version_id=version.version_id, config=evaluation)
    refinement = TranslationRefinementService(session, writer)
    revised, = refinement.refine_version(
        translation_version_id=originals[0].version_id, config=config, model_selection=["mistral"],
    )
    service.evaluate_translation_version(translation_version_id=revised.version_id, config=evaluation)
    synthesis, = refinement.synthesize_versions(
        translation_version_ids=[revised.version_id, originals[1].version_id],
        config=config, model_selection=["mistral"],
    )
    assert synthesis.status == "completed"
    assert len(writer.prompts) == 4
    assert all('"speaker": "Isaiah"' in prompt for _, prompt, _ in writer.prompts)
    stored_map = session.get(TranslationVersion, synthesis.version_id).run_manifest["chapter_reference_map"]
    assert stored_map == reference_map
    from ai_translator.evaluation.registry import EvaluatorRegistry
    evaluator = AuthorVoiceEvaluator(reference_map=stored_map)
    EvaluationService(session, judge, EvaluatorRegistry([evaluator])).evaluate_translation_version(
        translation_version_id=synthesis.version_id, config=evaluation, plugin_selection=[evaluator.plugin_id],
    )
    assert '"speaker":"Isaiah"' in judge.prompts[-1]
    assert "Preserve parallel lines." in judge.prompts[-1]


@pytest.mark.parametrize(("source", "proposal", "input_text", "neighbor", "finding"), [
    ("He was carried away in a vision.", "I was carried away in a vision.",
     "Lehi had a vision.", "", "added_first_person"),
    ("The Jews mocked him because he testified.", "The Jews laughed at me because I testified.",
     "The Jews laughed at Lehi because he testified.", "", "added_first_person"),
    ("They sought his life. But behold, I, Nephi, will show you.",
     "They tried to take my life, and I was afraid. But I, Nephi, will show you.",
     "They tried to take Lehi's life. But I, Nephi, will show you.", "", "added_first_person"),
    ("My father taught me in all his learning.",
     "My dad taught me the Jewish teachings and Egyptian writings.",
     "My father taught me many things.", "The learning of the Jews and the language of the Egyptians.",
     "neighbor_claim:Jewish and Egyptian instruction or language"),
    ("I do not make a full account of what my father wrote.",
     "I will only write about my own life.",
     "I won't write everything my father did.", "Then will I make an account of mine own life.",
     "neighbor_claim:a plan to write about the narrator’s own life"),
])
def test_scripture_edit_keeps_input_that_avoids_known_regression(source, proposal, input_text, neighbor, finding):
    from ai_translator.translation.verse_integrity import select_guarded_verse

    neighbors = [{"reference": "1:1:2", "text": neighbor}]
    text, fallback, remaining, attempted = select_guarded_verse(
        source, proposal, [{"text": input_text, "translation_version_id": "draft"}], neighbors,
    )
    assert text == input_text
    assert fallback == "draft"
    assert not remaining
    assert [issue["type"] for issue in attempted] == [finding]


def test_guarded_fallback_does_not_swap_lord_and_god():
    from ai_translator.translation.verse_integrity import select_guarded_verse

    text, fallback, _, _ = select_guarded_verse(
        "Then he prayed to the Lord.", "Then I prayed to the Lord.", [
            {"text": "Lehi prayed to God.", "translation_version_id": "first"},
            {"text": "Lehi prayed to the Lord.", "translation_version_id": "second"},
        ], [],
    )
    assert (text, fallback) == ("Lehi prayed to the Lord.", "second")


def test_verse_integrity_distinguishes_quotation_and_narrator():
    from ai_translator.translation.verse_integrity import verse_findings

    source = "And he read, saying: Wo to Jerusalem, for I have seen thine abominations! My father read many things."
    assert not verse_findings(
        source, 'Lehi read aloud, “Oh no, Jerusalem! I have seen your sins!” My father read many things.', [],
    )
    issue, = verse_findings(source, 'I read this aloud, “I have seen your sins!” My father read many things.', [])
    assert issue["type"] == "added_first_person"
    issue, = verse_findings(source, 'Lehi read, “I have seen your sins! My dad read many things.”', [])
    assert issue["type"] == "quote_absorbs_narration"
    assert not verse_findings(
        "I will make an account of mine own life.", "I will write about my own life.",
        [{"reference": "1:1:17", "text": "I will make an account of mine own life."}],
    )


def test_writer_receives_actor_cues_without_neighbor_facts():
    from ai_translator.translation.verse_context import writer_verse_context

    context = {"neighboring_source_verses": [{"reference": "1:1:2", "text": "Neighboring text"}],
               "chapter_reference": {"mentions": [
                   {"phrase": "he went", "referent": "Lehi", "role": "actor", "evidence_quote": "Other chapter facts"},
               ]}}
    assert writer_verse_context(context) == {"chapter_reference": {"mentions": [
        {"phrase": "he went", "referent": "Lehi", "role": "actor"},
    ]}}
    assert "neighboring_source_verses" in writer_verse_context({**context, "unresolved_references": True})


def test_refinement_records_the_input_used_when_rejecting_a_regression(translation_db):
    from ai_translator.translation.refinement import TranslationRefinementService

    session, _project, document, _first = translation_db
    verse = Chunk(document_id=document.id, stable_key="1:1:2", ordinal=2, source_hash="d" * 64,
                  source_text="And he saw the heavens open.",
                  locator={"book": "1 Nephi", "chapter": 1, "verse": 2})
    session.add(verse)
    session.commit()

    class Writer(FakeOllama):
        def generate(self, *, model, prompt, options=None):
            text = "I saw the heavens open." if "revise one translation" in prompt else "Lehi saw the sky open."
            return Generation(model, text, None, None, None, None)

    class Judge(FakeOllama):
        def generate(self, *, model, prompt, options=None, format=None):
            return Generation(model, '{"score":90,"confidence":1,"reasoning":"Compared."}', None, None, None, None)

    writer = Writer()
    config = make_config(target_locale="en", task_kind="simplification", target_reading_level="4th grade")
    original, = TranslationService(session, writer).translate_document(
        document_id=document.id, target_locale="en", config=config, model_selection=["mistral"],
    )
    judge = Judge()
    evaluation = EvaluationConfig(
        base_url=judge.base_url, timeout_seconds=1,
        evaluator_models={"qwen": EvaluatorModel("qwen", "qwen3:8b")},
        candidate_models=("qwen",), plugin_ids=("fidelity",),
    )
    EvaluationService(session, judge).evaluate_translation_version(
        translation_version_id=original.version_id, config=evaluation,
    )
    revised, = TranslationRefinementService(session, writer).refine_version(
        translation_version_id=original.version_id, config=config, model_selection=["mistral"],
    )
    text = session.scalar(select(TranslationSegment.target_text).where(
        TranslationSegment.translation_version_id == revised.version_id, TranslationSegment.chunk_id == verse.id,
    ))
    assert text == "Lehi saw the sky open."
    manifest = session.get(TranslationVersion, revised.version_id).run_manifest
    check = next(item for item in manifest["chunks"] if item["stable_key"] == verse.stable_key)["verse_integrity"]
    assert check["fallback_version_id"] == str(original.version_id)
    assert check["remaining_findings"] == []
    assert check["proposal_findings"][0]["type"] == "added_first_person"


def test_scripture_simplification_uses_only_neighbors_in_same_chapter(translation_db):
    session, _project, document, _first = translation_db
    for ordinal, chapter, key, source in [
        (2, 1, "1:1:2", "A nearby verse."),
        (3, 2, "1:2:1", "A different chapter."),
    ]:
        session.add(Chunk(document_id=document.id, stable_key=key, ordinal=ordinal,
                          source_text=source, source_hash="c" * 64,
                          locator={"book": "1 Nephi", "chapter": chapter, "verse": ordinal}))
    session.commit()
    client = FakeOllama()
    TranslationService(session, client).translate_document(
        document_id=document.id, target_locale="en", model_selection=["qwen"],
        config=make_config(target_locale="en", task_kind="simplification", target_reading_level="4th grade"),
    )
    first_prompt, second_prompt, third_prompt = [item[1] for item in client.prompts]
    assert '"narrator": "Nephi"' in first_prompt
    assert "A nearby verse." in first_prompt
    assert "A different chapter." not in second_prompt
    assert "A nearby verse." not in third_prompt


def test_multiple_models_create_distinct_immutable_candidates(translation_db):
    session, _project, document, chunk = translation_db
    client = FakeOllama()
    candidates = TranslationService(session, client).translate_document(
        document_id=document.id, target_locale="es", config=make_config()
    )
    assert [candidate.status for candidate in candidates] == ["completed"] * 3
    assert [candidate.version_number for candidate in candidates] == [1, 2, 3]
    versions = list(session.scalars(select(TranslationVersion).order_by(TranslationVersion.version_number)))
    assert len(versions) == 3
    assert len(list(session.scalars(select(TranslationSegment)))) == 3
    assert len(list(session.scalars(select(ModelRun)))) == 3
    assert len(list(session.scalars(select(PromptVersion)))) == 1
    assert all(version.run_manifest["prompt_template_hash"] for version in versions)
    assert all(chunk.source_text == "  In the beginning  " for _ in versions)


def test_repeated_translation_adds_versions_without_overwriting(translation_db):
    session, _project, document, _chunk = translation_db
    service = TranslationService(session, FakeOllama())
    config = make_config()
    service.translate_document(document_id=document.id, target_locale="es", config=config,
                               model_selection=["qwen"])
    service.translate_document(document_id=document.id, target_locale="es", config=config,
                               model_selection=["qwen"])
    versions = list(session.scalars(select(TranslationVersion).order_by(TranslationVersion.version_number)))
    assert [version.version_number for version in versions] == [1, 2]
    assert versions[0].id != versions[1].id
    segments = list(session.scalars(select(TranslationSegment).order_by(TranslationSegment.id)))
    assert len(segments) == 2


def test_failed_model_is_recorded_and_does_not_block_other_candidates(translation_db):
    session, _project, document, _chunk = translation_db
    candidates = TranslationService(session, FakeOllama(fail_model="mistral:latest")).translate_document(
        document_id=document.id, target_locale="es", config=make_config(),
        model_selection=["qwen", "mistral"],
    )
    assert [candidate.status for candidate in candidates] == ["completed", "failed"]
    assert candidates[1].error == "model unavailable"
    versions = list(session.scalars(select(TranslationVersion).order_by(TranslationVersion.version_number)))
    assert versions[1].run_manifest["error"] == "model unavailable"
    assert versions[1].content_hash is None


def test_glossary_and_memory_are_injected_into_prompt_and_audit_manifest(translation_db):
    session, project, document, _chunk = translation_db
    glossary = Glossary(project_id=project.id, name="Terms", source_locale="en", target_locale="es")
    session.add(glossary)
    session.flush()
    session.add(GlossaryEntry(glossary_id=glossary.id, source_term="beginning",
                              target_term="principio", notes="preferred"))
    session.add(TranslationMemory(project_id=project.id, source_locale="en", target_locale="es",
                                  source_text="In the beginning", target_text="En el principio",
                                  source_hash="other", approved=True))
    session.commit()
    client = FakeOllama()
    result = TranslationService(session, client).translate_document(
        document_id=document.id, target_locale="es", config=make_config(), model_selection=["qwen"]
    )[0]
    prompt = client.prompts[0][1]
    assert "beginning → principio (preferred)" in prompt
    assert "In the beginning → En el principio" in prompt
    version = session.get(TranslationVersion, result.version_id)
    chunk_manifest = version.run_manifest["chunks"][0]
    assert chunk_manifest["glossary_snapshot"][0]["target"] == "principio"
    assert chunk_manifest["translation_memory_snapshot"][0]["target"] == "En el principio"


def test_toml_configuration_resolves_qwen_mistral_gemma_and_direct_tag(tmp_path):
    config_path = tmp_path / "models.toml"
    config_path.write_text('''
[ollama]
base_url = "http://localhost:11434"
[translation]
target_locale = "es"
task_kind = "simplification"
target_reading_level = "4th grade"
candidate_models = ["qwen", "mistral", "gemma"]
[models.qwen]
name = "qwen3:8b"
[models.mistral]
name = "mistral:latest"
[models.gemma]
name = "gemma3:4b"
''', encoding="utf-8")
    config = TranslationConfig.from_file(config_path)
    assert [model.model_name for model in config.resolve_models()] == [
        "qwen3:8b", "mistral:latest", "gemma3:4b"
    ]
    assert config.target_reading_level == "4th grade"
    assert config.task_kind == "simplification"
    assert config.resolve_models(["qwen3:8b"])[0].model_name == "qwen3:8b"


def test_ollama_client_uses_non_streaming_generate_api(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({"model": "qwen3:8b", "response": "Hola", "done": True}).encode()

    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        captured["payload"] = json.loads(request.data)
        return FakeResponse()

    monkeypatch.setattr("ai_translator.translation.ollama.urlopen", fake_urlopen)
    result = OllamaClient(timeout_seconds=17).generate(
        model="qwen3:8b", prompt="Translate this", options={"temperature": 0.2}
    )
    assert captured["request"].full_url == "http://localhost:11434/api/generate"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["options"] == {"temperature": 0.2}
    assert captured["timeout"] == 17
    assert result.response == "Hola"


def test_unknown_model_alias_has_actionable_configuration_error():
    config = make_config()
    with pytest.raises(TranslationConfigurationError, match="Unknown model alias"):
        config.resolve_models(["unknown-model"])


def test_fourth_grade_english_simplification_is_a_distinct_prompted_task(translation_db):
    session, _project, document, _chunk = translation_db
    config = make_config(target_locale="en", task_kind="simplification",
                         target_reading_level="4th grade")
    client = FakeOllama()
    service = TranslationService(session, client)
    service.translate_document(document_id=document.id, target_locale="en", config=config,
                               model_selection=["qwen"])
    service.translate_document(document_id=document.id, target_locale="en", config=config,
                               model_selection=["qwen"], target_reading_level="8th grade")

    tasks = list(session.scalars(select(Translation).order_by(Translation.target_reading_level)))
    assert [(task.target_locale, task.task_kind, task.target_reading_level) for task in tasks] == [
        ("en", "simplification", "4th grade"),
        ("en", "simplification", "8th grade"),
    ]
    assert "4th grade reading level" in client.prompts[0][1]
    assert "reading-level simplification task" in client.prompts[0][1]
