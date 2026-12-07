"""Read the latest finalized sections of a Studio manuscript."""

import json
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select

from ai_translator.db.models import Book, Chapter, Chunk, PublishedOutput, Translation, TranslationSegment, TranslationVersion

PUBLISH_FORMAT = "studio-section-v1"


def translation_target(key):
    path = Path(__file__).with_name("translation-options.json")
    options = json.loads(path.read_text(encoding="utf-8"))
    entry = next((item for item in options if item["id"] == key), None)
    if not entry:
        raise ValueError("Select a configured translation target.")
    return entry


def document_sections(session, document):
    if document.domain != "scripture":
        return [{"id": "whole", "title": "Whole text",
                 "count": session.scalar(select(func.count()).select_from(Chunk).where(Chunk.document_id == document.id))}]
    rows = session.execute(select(Book, Chapter, func.count(Chunk.id)).join(Chapter, Chapter.book_id == Book.id)
                           .join(Chunk, Chunk.chapter_id == Chapter.id).where(Book.document_id == document.id)
                           .group_by(Book.id, Chapter.id).order_by(Book.ordinal, Chapter.ordinal))
    return [{"id": str(chapter.id), "book": book.title, "number": chapter.ordinal,
             "title": f"{book.title} {chapter.ordinal}", "count": count}
            for book, chapter, count in rows]


def finalized_manuscript(session, document, target):
    rows = session.scalars(select(PublishedOutput).join(TranslationVersion).join(Translation)
        .where(PublishedOutput.document_id == document.id, PublishedOutput.output_format == PUBLISH_FORMAT,
               Translation.document_id == document.id, Translation.target_locale == target["locale"],
               Translation.target_reading_level == target.get("readingLevel"))
        .order_by(PublishedOutput.published_at.desc(), PublishedOutput.id.desc()))
    published = {}
    for row in rows:
        published.setdefault(row.artifact_uri, row)

    manuscript = []
    scripture = document.domain == "scripture"
    for section in document_sections(session, document):
        row = published.get(f"studio-section:{section['id']}")
        if row is None:
            continue
        segments = (select(Chunk, TranslationSegment.target_text)
                    .join(TranslationSegment, TranslationSegment.chunk_id == Chunk.id)
                    .where(TranslationSegment.translation_version_id == row.translation_version_id,
                           Chunk.document_id == document.id).order_by(Chunk.ordinal))
        if scripture:
            segments = segments.where(Chunk.chapter_id == UUID(section["id"]))
        items = []
        for chunk, text in session.execute(segments):
            verse = chunk.locator["verse"] if scripture else None
            label = f"{section['title']}:{verse}" if verse is not None else f"Paragraph {chunk.ordinal}"
            items.append({"id": str(chunk.id), "source": chunk.source_text, "text": text,
                          "label": label, "verse": verse})
        manuscript.append({**section, "published": str(row.id), "items": items})
    return manuscript
