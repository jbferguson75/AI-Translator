"""Export finalized Studio chapters as a portable, buildless HTML reader."""

from __future__ import annotations

import argparse
import io
import json
import re
import sqlite3
from html import escape
from pathlib import Path
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ai_translator.db.models import Document

from manuscript import finalized_manuscript, translation_target


ASSETS = Path(__file__).with_name("reader")


def chapter_pages(sections):
    pages = []
    used = set()
    for index, section in enumerate(sections, start=1):
        book = section.get("book")
        if book:
            slug = re.sub(r"[^a-z0-9]+", "-", book.casefold()).strip("-") or "book"
            stem = f"{slug}-{section['number']}"
        else:
            stem = f"section-{index}"
        path = f"{stem}.html"
        suffix = 2
        while path in used:
            path = f"{stem}-{suffix}.html"
            suffix += 1
        used.add(path)
        pages.append({"path": path, "book": book, "chapter": section.get("number"), "title": section["title"]})
    return pages


def page_navigation(previous, following):
    def link(page, label):
        if page is None:
            return f'<span class="chapter-link" aria-disabled="true">{label}</span>'
        title, path = escape(page["title"]), escape(page["path"])
        return (f'<a class="chapter-link" href="{path}" data-chapter-link="{path}">'
                f'{label}<small>{title}</small></a>')

    return (f'<nav class="chapter-links" aria-label="Adjacent chapters">'
            f'{link(previous, "Previous chapter")}{link(following, "Next chapter")}</nav>')


def reader_entry(item, index, source_locale, target_locale):
    number = item.get("verse")
    number_label = f'<span class="verse-number" aria-hidden="true">{escape(str(number))}</span>' if number is not None else ""
    label = escape(item["label"])
    return f"""<article class="reader-entry">
  <div class="translation" lang="{escape(target_locale)}">
    <button type="button" class="verse-toggle" aria-expanded="false" aria-controls="original-{index}">
      {number_label}<span class="visually-hidden">{label} </span>
      <span class="reading-text">{escape(item['text'])}</span>
    </button>
  </div>
  <div class="original" id="original-{index}" lang="{escape(source_locale)}" hidden>
    <p class="original-label">Original</p>
    <p class="reading-text">{escape(item['source'])}</p>
  </div>
</article>"""


def render_page(title, source_locale, target, sections, pages, index):
    page, section = pages[index], sections[index]
    chapter_title = page["title"] if page["book"] else title
    label = "verse" if page["book"] else "paragraph"
    nav = page_navigation(pages[index - 1] if index else None, pages[index + 1] if index + 1 < len(pages) else None)
    navigation = (
        '<label>Book<select id="book-select"></select></label>'
        '<label>Chapter<select id="chapter-select"></select></label>' if page["book"] else ""
    )
    entries = "\n".join(reader_entry(item, number, source_locale, target["locale"])
                        for number, item in enumerate(section["items"], start=1))
    edition = escape(target["label"])
    volume = f'<p class="volume">{escape(title)}</p>' if page["book"] else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(chapter_title)} · {edition}</title>
<link rel="stylesheet" href="reader.css">
<script defer src="navigation.js"></script>
<script defer src="reader.js"></script>
</head>
<body data-reader-page="{escape(page['path'])}">
<main>
  <header class="reader-header">
    <a class="contents-return" href="index.html" data-chapter-link="index.html">Contents</a>
    {volume}
    <h1>{escape(chapter_title)}</h1>
    <p class="edition">{edition}</p>
  </header>
  <div class="reader-controls">
    {navigation}
    <button id="compare-toggle" type="button" aria-pressed="false">Show side by side</button>
  </div>
  {nav}
  <p class="reader-hint" id="reader-hint">Select a {label} to see its original wording.</p>
  <div class="comparison-head" hidden><span>Translation</span><span>Original</span></div>
  <section aria-labelledby="chapter-content">
    <h2 class="visually-hidden" id="chapter-content">{escape(chapter_title)} text</h2>
    {entries}
  </section>
  {nav}
</main>
</body>
</html>"""


def render_contents(title, target, pages):
    groups = {}
    for page in pages:
        groups.setdefault(page["book"], []).append(page)

    def chapter_link(page):
        path = escape(page["path"])
        if page["book"]:
            label = f'<span class="visually-hidden">Chapter </span>{escape(str(page["chapter"]))}'
        else:
            label = escape(page["title"])
        return f'<li><a href="{path}" data-chapter-link="{path}">{label}</a></li>'

    contents = []
    for book, entries in groups.items():
        heading = f"<h3>{escape(book)}</h3>" if book else ""
        links = "".join(chapter_link(page) for page in entries)
        contents.append(f'<div class="contents-group">{heading}<ul>{links}</ul></div>')

    edition = escape(target["label"])
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · Table of contents</title>
<link rel="stylesheet" href="reader.css">
<script defer src="reader.js"></script>
</head>
<body>
<main>
  <header class="reader-header title-page">
    <h1>{escape(title)}</h1>
    <p class="edition">{edition}</p>
  </header>
  <nav class="contents" aria-labelledby="contents-heading">
    <h2 id="contents-heading">Table of contents</h2>
    {"".join(contents)}
  </nav>
</main>
</body>
</html>"""


def build_reader_archive(title, source_locale, target, sections):
    if not sections:
        raise ValueError("Finalize a section in Review before exporting HTML.")
    pages = chapter_pages(sections)
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name in ("reader.css", "reader.js"):
            archive.writestr(name, (ASSETS / name).read_bytes())
        archive.writestr("navigation.js", "window.readerPages = " + json.dumps(pages, ensure_ascii=True) + ";\n")
        archive.writestr("index.html", render_contents(title, target, pages))
        for index, item in enumerate(pages):
            archive.writestr(item["path"], render_page(title, source_locale, target, sections, pages, index))
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("ai_translator.db"))
    parser.add_argument("--document", type=UUID, required=True, help="Studio source document ID")
    parser.add_argument("--target", required=True, help="Translation target ID from translation-options.json")
    parser.add_argument("--output", type=Path, required=True, help="Destination ZIP file")
    args = parser.parse_args()
    try:
        target = translation_target(args.target)
        uri = args.database.expanduser().resolve(strict=True).as_uri() + "?mode=ro"
        engine = create_engine("sqlite+pysqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
        try:
            with Session(engine) as session:
                document = session.get(Document, args.document)
                if document is None:
                    raise ValueError("Source document was not found.")
                archive = build_reader_archive(document.title, document.source_locale, target,
                                               finalized_manuscript(session, document, target))
        finally:
            engine.dispose()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("xb") as output:
            output.write(archive)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f"Static reader written to {args.output.resolve()}")


if __name__ == "__main__":
    main()
