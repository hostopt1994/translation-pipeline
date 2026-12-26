(() => {
  const root = window.READER_ROOT || './';
  const books = window.READER_BOOKS || [];
  const normalize = value => value.toLocaleLowerCase().replace(/[^a-z0-9]/g, '');
  const form = document.querySelector('.reader-navigation');
  const input = form?.querySelector('input[name="ref"]');
  // Custom validity blocks submit events until the message is cleared.
  input?.addEventListener('input', () => input.setCustomValidity(''));

  function findBook(value) {
    const key = normalize(value);
    const exact = books.filter(book => book.names.some(name => normalize(name) === key));
    if (exact.length === 1) return exact[0];
    const matches = books.filter(book => book.names.some(name => normalize(name).startsWith(key)));
    if (matches.length === 1) return matches[0];
    if (matches.length > 1) throw new Error(`“${value}” matches more than one book; type more letters.`);
    throw new Error(`No available book matches “${value}”.`);
  }

  form?.addEventListener('submit', event => {
    event.preventDefault();
    const match = input.value.match(/^\s*(.+?)\s+(\d+)(?:\s*[:.]\s*(\d+)|\s+(\d+))?(?:\s*[-–—]\s*(?:(\d+)\s*[:.]\s*)?(\d+))?\s*$/);
    if (!match) {
      try {
        const book = findBook(input.value.trim());
        const chapter = book.chapters[0];
        if (!chapter) throw new Error(`${book.name} has no available chapters.`);
        input.setCustomValidity('');
        window.location.href = `${root}${encodeURIComponent(book.id)}/${chapter}.html`;
        return;
      } catch (error) {
        input.setCustomValidity(error.message || 'Enter a book and chapter, optionally followed by a verse or range.');
        input.reportValidity();
        return;
      }
    }
    input.setCustomValidity('');
    try {
      const book = findBook(match[1]);
      const chapter = Number(match[2]);
      if (!book.chapters.includes(chapter)) throw new Error(`${book.name} has no chapter ${chapter}.`);
      const verse = match[3] || match[4];
      const query = verse ? `?verse=${encodeURIComponent(verse)}` : '';
      window.location.href = `${root}${encodeURIComponent(book.id)}/${chapter}.html${query}`;
    } catch (error) {
      input.setCustomValidity(error.message);
      input.reportValidity();
    }
  });

  const requestedVerse = new URLSearchParams(window.location.search).get('verse');
  if (requestedVerse) {
    const target = Number(requestedVerse);
    const row = [...document.querySelectorAll('.verse-row[data-verse]')].find(item => {
      const [chapter, first] = item.dataset.verse.split(':').map(Number);
      const [endChapter, last] = (item.dataset.endVerse || item.dataset.verse).split(':').map(Number);
      return chapter === endChapter && target >= first && target <= last;
    });
    if (row) row.scrollIntoView({block: 'start'});
  }
})();
