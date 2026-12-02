(function scriptureJson() {
  "use strict";

  function record(value, location) {
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      throw new Error(`${location} must be an object.`);
    }
    return value;
  }

  function entries(value, location, parse) {
    if (!Array.isArray(value) || !value.length) {
      throw new Error(`${location} must be a nonempty array.`);
    }
    const seen = new Set();
    return value.map((entry, index) => {
      const here = `${location}[${index}]`;
      const result = parse(record(entry, here), here, index + 1);
      if (!Number.isSafeInteger(result.number) || result.number < 1) {
        throw new Error(`${here} needs a positive integer number.`);
      }
      if (seen.has(result.number)) {
        throw new Error(`${location} contains duplicate number ${result.number}.`);
      }
      seen.add(result.number);
      return result;
    }).sort((a, b) => a.number - b.number);
  }

  window.parseScriptureJson = function parseScriptureJson(text, filename) {
    const root = record(JSON.parse(text.replace(/^\uFEFF/, "")), "The JSON root");
    const books = entries(root.books ?? (root.book == null ? undefined : [root.book]), "books",
      (book, bookLocation, bookIndex) => {
        const name = book.title ?? book.name ?? book.book;
        if (typeof name !== "string" || !name.trim()) {
          throw new Error(`${bookLocation} needs a book title.`);
        }
        const chapters = entries(book.chapters, `${bookLocation}.chapters`, (chapter, here, chapterIndex) => {
          const number = chapter.number ?? chapter.chapter ?? chapterIndex;
          const verses = entries(chapter.verses, `${here}.verses`, (verse, verseLocation, verseIndex) => {
            const source = verse.text ?? verse.original_text;
            if (typeof source !== "string" || !source.trim()) {
              throw new Error(`${verseLocation} needs verse text.`);
            }
            return { number: verse.number ?? verse.verse ?? verseIndex, source };
          });
          return { number, title: `${name.trim()} ${number}`, verses };
        });
        return { number: book.number ?? bookIndex, title: name.trim(), chapters };
      });
    if (root.title != null && typeof root.title !== "string") throw new Error("Document title must be text.");
    if (root.source_locale != null && typeof root.source_locale !== "string") throw new Error("Source locale must be text.");
    return { title: root.title?.trim() || filename.replace(/\.json$/i, ""), locale: root.source_locale || "en", books };
  };
})();
