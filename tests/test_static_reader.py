import io
from pathlib import Path
from zipfile import ZipFile

import pytest


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gui-prototype"))
    import static_reader
    return static_reader


def test_reader_archive_links_chapters_across_books_and_keeps_text_local(reader):
    def section(book, chapter, text):
        return {"book": book, "number": chapter, "title": f"{book} {chapter}",
                "items": [{"verse": 7, "label": f"{book} {chapter}:7", "source": "Original <word>",
                           "text": text}]}

    archive = reader.build_reader_archive("<Example>", "en", {"label": "Spanish", "locale": "es"}, [
        section("1 Nephi", 1, "First & foremost"), section("1 Nephi", 3, "Next included"),
        section("2 Nephi", 1, "Another book"),
    ])
    with ZipFile(io.BytesIO(archive)) as website:
        assert set(website.namelist()) == {"index.html", "1-nephi-1.html", "1-nephi-3.html",
                                         "2-nephi-1.html", "reader.css", "reader.js", "navigation.js"}
        contents = website.read("index.html").decode()
        assert "<h1>&lt;Example&gt;</h1>" in contents
        assert "Table of contents" in contents
        assert contents.index("<h3>1 Nephi</h3>") < contents.index("<h3>2 Nephi</h3>")
        assert all(f'href="{page}"' in contents for page in ("1-nephi-1.html", "1-nephi-3.html", "2-nephi-1.html"))
        assert "First &amp; foremost" not in contents
        first = website.read("1-nephi-1.html").decode()
        assert 'href="index.html"' in first and ">Contents</a>" in first
        assert "1-nephi-3.html" in first and "Next included" not in first
        assert "First &amp; foremost" in first and "Original &lt;word&gt;" in first
        assert 'id="original-1" lang="en" hidden' in first and 'lang="es"' in first
        assert "&lt;Example&gt;" in first
        assert 'class="verse-number" aria-hidden="true">7</span>' in first
        middle = website.read("1-nephi-3.html").decode()
        assert 'href="1-nephi-1.html"' in middle and 'href="2-nephi-1.html"' in middle
        assert "fetch(" not in website.read("reader.js").decode()
        assert website.testzip() is None


def test_reader_prose_has_no_verse_numbers_and_empty_exports_require_review(reader):
    target = {"label": "English", "locale": "en"}
    with pytest.raises(ValueError, match="Finalize a section"):
        reader.build_reader_archive("A book", "en", target, [])
    archive = reader.build_reader_archive("A book", "en", target, [
        {"title": "Whole text", "items": [{"verse": None, "label": "Paragraph 1", "source": "Old", "text": "New"}]},
    ])
    with ZipFile(io.BytesIO(archive)) as website:
        contents = website.read("index.html").decode()
        assert 'href="section-1.html"' in contents and "Whole text" in contents
        html = website.read("section-1.html").decode()
        assert 'class="verse-number"' not in html
        assert 'id="book-select"' not in html
        assert "Select a paragraph" in html
