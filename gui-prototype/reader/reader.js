(() => {
  "use strict";
  const chapterLinks = document.querySelectorAll("[data-chapter-link]");
  const comparing = () => location.hash === "#compare";
  const destination = path => path + (comparing() ? "#compare" : "");
  function updateLinks() {
    for (const link of chapterLinks) link.href = destination(link.dataset.chapterLink);
  }

  const pages = window.readerPages;
  if (!pages) {
    updateLinks();
    window.addEventListener("hashchange", updateLinks);
    return;
  }
  const page = pages.find(item => item.path === document.body.dataset.readerPage);
  const bookSelect = document.querySelector("#book-select");
  const chapterSelect = document.querySelector("#chapter-select");
  const compareToggle = document.querySelector("#compare-toggle");
  const comparisonHead = document.querySelector(".comparison-head");
  const hint = document.querySelector("#reader-hint");
  const verses = [...document.querySelectorAll(".verse-toggle")].map(button => ({
    button,
    original: document.getElementById(button.getAttribute("aria-controls")),
    expanded: false,
  }));

  if (bookSelect) {
    const books = [...new Set(pages.map(item => item.book))];
    books.forEach(book => bookSelect.add(new Option(book, book, false, page.book === book)));
    pages.filter(item => item.book === page.book).forEach(item => {
      chapterSelect.add(new Option(item.chapter, item.path, false, page.path === item.path));
    });
    bookSelect.addEventListener("change", () => {
      const first = pages.find(item => item.book === bookSelect.value);
      if (first) location.assign(destination(first.path));
    });
    chapterSelect.addEventListener("change", () => location.assign(destination(chapterSelect.value)));
  }

  function renderVerse(verse) {
    const showOriginal = comparing() || verse.expanded;
    verse.original.hidden = !showOriginal;
    verse.button.setAttribute("aria-expanded", String(showOriginal));
    verse.button.disabled = comparing();
  }

  for (const verse of verses) {
    verse.button.addEventListener("click", () => {
      verse.expanded = !verse.expanded;
      renderVerse(verse);
    });
  }

  function renderMode() {
    const compare = comparing();
    document.body.classList.toggle("comparing", compare);
    compareToggle.setAttribute("aria-pressed", String(compare));
    compareToggle.textContent = compare ? "Hide side by side" : "Show side by side";
    hint.hidden = compare;
    comparisonHead.hidden = !compare;
    verses.forEach(renderVerse);
    updateLinks();
  }

  compareToggle.addEventListener("click", () => {
    location.hash = comparing() ? "read" : "compare";
  });
  window.addEventListener("hashchange", renderMode);
  renderMode();
})();
