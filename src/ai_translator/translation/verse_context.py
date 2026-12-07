import json
from collections.abc import Sequence
from typing import Any


def speaker_voice_notes(entry: dict, source_text: str) -> list[dict]:
    """Return speaking spans with exact source text, leaving uncertainty for review."""
    spans = entry.get("speaker_spans", [])
    if not isinstance(spans, list):
        return []
    return [
        {key: span[key] for key in ("speaker", "source_span", "voice_note")}
        for span in spans
        if isinstance(span, dict) and all(
            isinstance(span.get(key), str) and span[key].strip()
            for key in ("speaker", "source_span", "voice_note")
        ) and span["source_span"] in source_text
    ]


def writer_verse_context(context: dict) -> dict:
    """Give writers the resolved references without supplying nearby facts as drafting material."""
    chapter_reference = context.get("chapter_reference")
    context = dict(context)
    unresolved = context.pop("unresolved_references", False)
    if chapter_reference is None:
        return context
    if not unresolved:
        context.pop("neighboring_source_verses", None)
    context["chapter_reference"] = {"mentions": [
        {key: mention[key] for key in ("phrase", "role", "referent") if key in mention}
        for mention in chapter_reference["mentions"]
    ]}
    return context


def verse_contexts(chunks: Sequence[Any], reference_map: dict | None = None) -> dict:
    """Render nearby source verses from the same chapter, keyed by chunk ID."""
    contexts = {}
    for index, chunk in enumerate(chunks):
        locator = chunk.locator or {}
        book, chapter = locator.get("book"), locator.get("chapter")
        if book is None or chapter is None:
            continue
        neighbors = [
            {"reference": neighbor.stable_key, "text": neighbor.source_text}
            for neighbor in chunks[max(0, index - 1):index + 2]
            if neighbor.id != chunk.id
            and (neighbor.locator or {}).get("book") == book
            and (neighbor.locator or {}).get("chapter") == chapter
        ]
        context = {"neighboring_source_verses": neighbors}
        entry = (reference_map or {}).get(chunk.stable_key, {})
        notes = speaker_voice_notes(entry, chunk.source_text)
        if notes:
            context["speaker_voice_notes"] = notes
        if "mentions" in entry or reference_map == {}:
            if any(not mention.get("referent") for mention in entry.get("mentions", [])):
                context["unresolved_references"] = True
            context["chapter_reference"] = {
                **{key: value for key, value in entry.items() if key not in {"speaker_spans", "speaker_warning"}},
                "mentions": [mention for mention in entry.get("mentions", []) if mention.get("referent")],
            }
            contexts[chunk.id] = json.dumps(context, ensure_ascii=False)
            continue
        if locator.get("author"):
            context["narrator"] = locator["author"]
        if book == "1 Nephi" and chapter == 1:
            context["narrator"] = "Nephi"
            context["relationship"] = "Lehi is Nephi's father."
            verse = locator.get("verse")
            if isinstance(verse, int) and (5 <= verse <= 15 or 18 <= verse <= 20):
                context["reference_note"] = (
                    "The person praying, seeing the vision, reading, or preaching in this account is Lehi. "
                    "Nephi narrates and speaks in his own voice in the closing part of verse 20."
                )
        contexts[chunk.id] = json.dumps(context, ensure_ascii=False)
    return contexts
