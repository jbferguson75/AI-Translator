(function plainTextImport() {
  "use strict";

  window.parseBookText = function parseBookText(text, filename) {
    if (!text.trim()) throw new Error("The text file is empty.");
    const title = filename.replace(/\.txt$/i, "").trim() || "Text import";
    const sections = [];
    const lines = text.match(/[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$/g) || [];
    const numberedHeading = /^chapter[ \t]+(?:[0-9]+|[ivxlcdm]+)(?:[ \t]*[:.\u2013\u2014-][ \t]*.+)?$/i;
    let section = { number: 1, title: "Whole text", units: [] };
    let paragraph = "";
    let paragraphNumber = 0;

    function appendUnit(source, heading = false) {
      const unit = { number: section.units.length + 1, source };
      if (heading) unit.heading = true;
      else unit.paragraph = ++paragraphNumber;
      section.units.push(unit);
    }

    function closeParagraph() {
      if (paragraph.trim()) {
        appendUnit(paragraph);
        paragraph = "";
      }
    }

    for (const line of lines) {
      if (numberedHeading.test(line.trim())) {
        closeParagraph();
        if (section.units.length) {
          const previous = section.units.at(-1);
          previous.source += paragraph;
          paragraph = "";
          if (section.title === "Whole text") section.title = "Opening material";
          sections.push(section);
          section = { number: sections.length + 1, title: line.trim(), units: [] };
          paragraphNumber = 0;
        } else {
          section.title = line.trim();
        }
        appendUnit(paragraph + line, true);
        paragraph = "";
      } else {
        paragraph += line;
        if (!line.trim()) closeParagraph();
      }
    }

    closeParagraph();
    if (paragraph) section.units.at(-1).source += paragraph;
    sections.push(section);
    return { kind: "text", title, locale: "en", books: [{ number: 1, title, chapters: sections }] };
  };
})();
