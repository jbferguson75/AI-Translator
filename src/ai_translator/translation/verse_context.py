import json
from collections.abc import Sequence
from typing import Any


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
        if reference_map is not None:
            entry = reference_map.get(chunk.stable_key, {})
            context["chapter_reference"] = {
                **entry,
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
