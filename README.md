# Common Texts

A reader and translation workspace for Scripture, classical literature, and civic works.

© 2026 Jonathan Rodriguez, Son of God. Code is licensed under MIT; original translations and notes are licensed under CC BY-SA 4.0. See [TEXT-LICENSE.md](TEXT-LICENSE.md) and [ATTRIBUTIONS.md](ATTRIBUTIONS.md) for scope and source credits.

## Install in the intended location

The project is prepared for `~/projects/translation-pipeline` (equivalent to `/home/jrodrig/projects/translation-pipeline` on the intended computer). Copy this project folder there. This environment **cannot write to the user's local computer**.

```bash
mkdir -p /home/jrodrig/projects
cp -a translation-pipeline /home/jrodrig/projects/
cd /home/jrodrig/projects/translation-pipeline
```

Python 3.10+; no third-party Python packages. Model requests use the ChatGPT plan profile created by signing in through the standalone Common Texts app.

## Run

```bash
python3 translate_units.py /path/to/units_Gen.csv --limit 3
python3 translate_units.py /path/to/units_John.csv
python3 translate_units.py --lookup 1:3 --book Gen
python3 -m unittest discover -s tests -v
```

The translator uses the app's local ChatGPT plan profile at `scripture_app_data/chatgpt_profile.json`. Sign in once through the standalone app, or provide another profile path with `--chatgpt-profile`. `--index-model` can select a different model for verse and note indexing.

Results are persisted in `translations.sqlite` (or a custom `--db`). It stores the full translation, passage spans, and linked notes. The pipeline resumes previous completed runs.

## Portable corpus backups

Run `python3 corpus_backup.py export common-texts-backup.zip` to create a compressed snapshot containing all book registrations and unit boundaries, completed translations marked final, their indexes and validation results, and registered source files. Unfinished and non-final translations are excluded. Paths in the archive are relative to the project root; the export contains no sign-in profile. The archive can be checked into Git, subject to source license requirements.

To replace the current database, first stop the standalone server and all translation jobs, then run `python3 corpus_backup.py restore common-texts-backup.zip`. Restore checks database integrity and installs missing source files; if an existing source differs, move it aside before restoring. The current database is replaced, so save a separate backup first if it contains work to keep. The restore does not merge databases. Personal reader notes stored in browser or device storage are not part of this backup.

The translator uses the available ChatGPT plan model with reasoning effort `low`; override with `--reasoning-effort`.

## Standalone Common Texts app

Start the local browser app with `python3 standalone_app.py`, then open `http://127.0.0.1:8765`. The root opens the Reader, which places chapter text and its notes side by side on wide screens and stacks them on narrow screens. The translation service is at `/translation`; enter a reference such as `Gen 1 1-5`, `Ps 22-23` (whole chapters), or `Phil 4:1-5:1`. Its result cards can invalidate and re-query an individual translation unit. The service downloads and caches the original-language source, creates and stores book-wide unit boundaries using the segmenter's Hebrew or Greek edition rules, then translates only missing complete units through the same signed-in ChatGPT plan flow used by DailySoulcraft's Scripture tab. It stores boundaries and translations in `translations.sqlite`. The OAuth profile is kept in a user-only permissions file under `scripture_app_data`. Hebrew boundaries use OSHB manuscript divisions and the segmenter's size fallback; Psalms remain one chapter per unit under 450 Hebrew words, while longer chapters are split at verse boundaries. Psalm 119 remains split into its 22 Hebrew-alphabet stanzas. An OpenLXX comparison is used only if you configure it in the generator, since the app does not assume a local OpenLXX database.

## Offline reader site and Android app

Run `python3 build_reader_site.py` to export the current configured reader content as a static site in `reader_site/`. It keeps a local export manifest and rebuilds only chapters whose source text or translation data changed. A renderer or global Contents change refreshes all pages. The first run without a manifest creates a full baseline; later runs skip unchanged pages. That directory can be hosted on a static web host. It contains only the reader and no translation-service link or route.

Personal notes remain local and usable offline. To enable on-demand Google Drive sync, enable the Drive API in the same Google Cloud project used for the Android OAuth app and create a Web application OAuth client. Put its public client ID in the ignored file `scripture_app_data/google_drive_oauth.json` as `{"web_client_id":"…apps.googleusercontent.com"}`, or set `COMMON_TEXTS_GOOGLE_CLIENT_ID` when starting the local server or exporting the static site. Add the deployed site origin and `http://localhost:8765` as authorized JavaScript origins. Register the Android package `org.translationpipeline.reader` with the signing certificate fingerprints used by the app. No OAuth client secret belongs in this app. Drive sync uses the app-specific `drive.appdata` scope and runs only when the user asks to sync; ordinary reading and note editing stay offline.

To rebuild selected pages immediately, use `python3 build_reader_site.py --book AthPol` or `python3 build_reader_site.py --page AthPol:1`. Either option can be repeated, and they can be combined. Selected exports leave other pages untouched; after changes to the renderer or shared Contents, run a full export to update the rest of the site before distributing it.

Keep the local `python3 standalone_app.py` server in authoring mode: it continues to expose `/translation` and the local reader link. For public upload, publish only `reader_site/`; do not expose the Python authoring server.

The Android WebView app in `android-reader/` packages the same static site into its APK. Build it after exporting with:

```bash
cd android-reader
./gradlew assembleDebug
```

The app has no Internet permission; the UI and exported chapter content are bundled, so first launch and reading work offline. A newer content snapshot is delivered by building and installing a newer APK.

## Whole-unit guarantee

The input must be a `units_<book>.csv` file with `book`, `unit`, `start`, and `end` columns, where the IDs are consecutive starting at 1. The program rejects overlapping or unordered rows and verifies the boundaries exist in the primary original-language corpus. Adjacent selected rows must be contiguous relative to the corpus (no omitted source verse between them).

For **each** unit translation request, `<reference>` is constructed only from that row's entire `start`–`end` range. `--limit` selects whole rows, never verses within a row. The attached primary source passage covers the same range. It does not request an individually translated verse or a truncated unit.

**Important limit:** These checks guarantee integrity *relative to the supplied CSV*, but cannot prove that the upstream segmenter correctly identified a complete discourse unit or that someone has not edited a CSV to introduce arbitrary unit divisions. Verify upstream segmentation before publishing translations.

Source texts are downloaded automatically when possible. Use `--primary-tsv` for a local original-language edition and `--sources` for noncanonical works. The application does not use English/Latin resources to establish original-language meaning. For Hebrew Bible texts, the Greek Septuagint is not treated as an original Hebrew composition.

Use `--dry-run` to preview the exact full-range translation prompts without paying for requests. The dry run uses a placeholder instead of downloading original text.

## Request pacing

Use `--delay 10` to pause ten seconds between units, or `--limit 3` to process only three selected units. Translation and indexing use separate ChatGPT plan requests.
# Literary source: Homer's Odyssey

The supported source is Homer, *Odyssey*, Greek text edited by A. T. Murray
(1919), Perseus Digital Library, `urn:cts:greekLit:tlg0012.tlg002.perseus-grc2`.
Its TEI file identifies a [CC BY-SA 4.0 license](https://creativecommons.org/licenses/by-sa/4.0/)
and asks reusers to credit [Perseus](https://www.perseus.tufts.edu/), link the
[source repository](https://github.com/PerseusDL/canonical-greekLit), and offer
corrections to Perseus. Review the source's license and its attribution and
share-alike terms before distributing adapted data or translations.

Download the Greek TEI edition and generate line-addressed source and units:

```sh
curl -fL 'https://raw.githubusercontent.com/PerseusDL/canonical-greekLit/master/data/tlg0012/tlg002/tlg0012.tlg002.perseus-grc2.xml' -o odyssey-perseus.xml
python3 translation_units.py Odyssey --perseus-tei odyssey-perseus.xml --export-primary-tsv odyssey-greek.tsv --out units_Odyssey.csv
python3 translate_units.py units_Odyssey.csv --primary-tsv odyssey-greek.tsv --dry-run --limit 1
```

The chunker uses book boundaries, TEI editorial paragraph markers and sentence
punctuation as cues. The resulting boundaries are provisional: review speech,
enjambment and narrative continuity, especially units flagged for review.
The translation CLI selects the literary prose prompt for `Odyssey`. The
standalone web app and reader do not yet support this work or its line references.

# Literary source: Constitution of the Athenians

The supported Greek source is Aristotle, *Constitution of the Athenians*,
edited by Frederic G. Kenyon (Oxford Classical Texts, 1920), Perseus Digital
Library, `urn:cts:greekLit:tlg0086.tlg003.perseus-grc2`. Perseus identifies the
TEI text as CC BY-SA 4.0. Credit Perseus with a link to its repository, retain
the share-alike terms for adapted material, and offer corrections to Perseus.

Download the text and generate section-addressed source and units:

```sh
mkdir -p athpol
curl -fL 'https://raw.githubusercontent.com/PerseusDL/canonical-greekLit/master/data/tlg0086/tlg003/tlg0086.tlg003.perseus-grc2.xml' -o athpol/athpol-perseus.xml
python3 translation_units.py AthPol --perseus-tei athpol/athpol-perseus.xml --export-primary-tsv athpol/athpol-greek.tsv --out athpol/units_AthPol.csv
python3 translate_units.py athpol/units_AthPol.csv --primary-tsv athpol/athpol-greek.tsv --dry-run --limit 1
```

Review the generated units and dry-run prompt before requesting translations.
The source addresses are section.subsection numbers, not Bekker line numbers.
Register the prepared work for the translation page and reader with
`python3 register_athpol.py`. Enter `AthPol 1` or `Constitution of the
Athenians 1` to open its first section. Translation requests use the shared
literary translation template.

## Read-only MCP study server

`study_mcp.py` gives Codex access to the current completed translation units.
It offers `list_works`, `get_passage` (including notes and optional surrounding
verse numbers), and `search_corpus` (literal phrase search with pagination).
The server opens `translations.sqlite` in SQLite read-only mode and builds its
search index in memory. Literary paragraph addresses are estimates. Passage
results include source references without a current completed unit when the
registered source file is available; an absent coverage list means the source
file was unavailable. Passage text comes from indexed spans, so presentation
and quotation adjustments made only by the reader may differ.

Create a Python environment and install the MCP SDK (on Debian/Ubuntu, install
`python3-venv` first if necessary):

```sh
python3 -m venv .venv
.venv/bin/pip install 'mcp[cli]'
codex mcp add corpus-study -- "$PWD/.venv/bin/python" "$PWD/study_mcp.py"
```

Restart Codex after registering the server. For another database, set
`STUDY_DB` to its absolute path with `codex mcp add --env STUDY_DB=/path/to/database ...`.
Codex sends retrieved text to its online model. This server only reads the
corpus; other Codex tools retain their own permissions.
