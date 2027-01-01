# Source editions

Three David Hume essays can be registered with `python3 setup_civic_works.py --hume`. Each uses chapter 1 and sequential paragraph references. `Hume Contract` and `Hume Government` use [Project Gutenberg 59792](https://www.gutenberg.org/ebooks/59792); `Hume Parliament` uses [Project Gutenberg 36120](https://www.gutenberg.org/ebooks/36120). The text is original English. The separately headed editorial notes in the Political Discourses edition are excluded; notes in the Parliament edition are retained as source notes.

The Rhode Island works are registered with `python3 setup_civic_works.py --rhode-island`:

- `rhode-island-charter.html`: [1663 Royal Charter](https://en.wikisource.org/wiki/The_Federal_and_State_Constitutions/Charter_of_Rhode_Island_and_Providence_Plantations%E2%80%941663), original English transcription in *The Federal and State Constitutions*; lookup `RI Charter`, chapter 1 and sequential source paragraphs.
- `rhode-island-constitution-1842.html`: [1842 constitution](https://en.wikisource.org/wiki/The_Federal_and_State_Constitutions/Constitution_of_Rhode_Island%E2%80%941842), original English transcription in the same collection; lookup `RI Constitution`, original article and section numbers. The preamble is included with Article I, Section 1; unnumbered articles use section 1. Later amendments are excluded.

These source files are registered in the local translation corpus. Run
`python3 setup_civic_works.py` to prepare them in a fresh database; existing
registrations are left intact. The extractor requires Beautiful Soup 4.

- `locke-first/`: John Locke, *First Treatise of Government*, 1764 edition, English, [Wikisource](https://en.wikisource.org/wiki/Two_Treatises_of_Government_(1764)/Book_I). Chapters 1–4 are separate files; `book-i.html` starts at section 44. The transcription should be checked against the linked scans, especially where words appear corrupted.
- `locke-second.txt`: John Locke, *Second Treatise of Government*, English, [Project Gutenberg 7370](https://www.gutenberg.org/ebooks/7370). The file includes introductory and other material as well as the treatise.
- `declaration.html`: *Declaration of Independence*, English, [National Archives transcription](https://www.archives.gov/founding-docs/declaration-transcript), based on the Stone engraving.
- `rousseau-contrat-social.html`: Jean-Jacques Rousseau, *Du contrat social*, 1762 edition, French, [Wikisource](https://fr.wikisource.org/wiki/Du_contrat_social/%C3%89dition_1762/Texte_entier). The file includes the table of contents and notes, as well as the text.
- The U.S. founding document source pages are stored below. Run `python3 setup_civic_works.py --founding-docs` to extract and register them.
  - `articles-of-confederation.html`: [National Archives transcription](https://www.archives.gov/milestone-documents/articles-of-confederation).
  - `constitution.html`: [National Archives Constitution transcription](https://www.archives.gov/founding-docs/constitution-transcript).
  - `bill-of-rights.html`: [National Archives Bill of Rights transcription](https://www.archives.gov/founding-docs/bill-of-rights-transcript), used for Amendments I–X.
  - `amendments-11-27.html`: [National Archives transcription of Amendments XI–XXVII](https://www.archives.gov/founding-docs/amendments-11-27).

The lookup names are `US Confederation Articles`, `Preamble`, `Constitution`, and `Amendments`. `US Confederation Articles` uses the original Article number as chapter and sequential source paragraphs as verses. `Preamble` is kept separate so the Constitution's original Article and Section numbers remain unchanged. `Constitution` uses Article numbers as chapters and Section numbers as verses. `Amendments` uses amendment numbers as chapters and Section numbers as verses; amendments without numbered sections use verse 1. The Bill of Rights is included as Amendments I–X, not duplicated as a second book.

For the Articles of Confederation, extraction stops after the ratification text in Article XIII and excludes National Archives webpage footer text.

Extraction details:

- The four separate Locke pages contain sections 1–43; the Book I page begins with section 44. Keep those source section numbers when joining the files.
- Rousseau's source has four books and 48 chapter headings. The third book heading is an `h3` rather than an `h2`, and the preliminary table of contents precedes the actual book headings. Preserve the book and chapter structure when parsing it.
- The Locke and Declaration inputs are original English. Their modernization prompt must not tell the model to avoid English source texts or consult Greek speakers. Rousseau's input requires a French-language prompt.

Lookup names are `1 Locke`, `2 Locke`, `Declaration`, and `1 Rousseau` through `4 Rousseau`.
For Locke, use the treatise's actual chapter numbers as chapters and the original
numbered section numbers as verses.
The Declaration uses chapter 1 with sequential source paragraphs. Each Rousseau
book has its own app name; its actual chapter numbers are chapters and source
paragraph numbers within those chapters are verses. Source
notes in Rousseau are included beside their references. Chunk boundaries are
provisional, and unusually long source sections remain intact.

The underlying historical texts are public domain; retain source and edition attribution and review any terms applying to digital transcriptions and editorial material.
