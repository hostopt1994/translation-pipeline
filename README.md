# Translation Pipeline

Single-entry-point original-language translation-to-SQLite project.

## Install in the intended location

The project is prepared for `~/projects/translation-pipeline` (equivalent to `/home/jrodrig/projects/translation-pipeline` on the intended computer). Copy this project folder there. This environment **cannot write to the user's local computer**.

```bash
mkdir -p /home/jrodrig/projects
cp -a translation-pipeline /home/jrodrig/projects/
cd /home/jrodrig/projects/translation-pipeline
```

Python 3.10+; no third-party Python packages. By default, model requests use the Codex CLI and the ChatGPT account already signed in there. Install Codex CLI and sign in with ChatGPT before running a translation. Codex work uses your plan's Codex allowance and limits; it is not OpenAI API billing.

## Run

```bash
python3 translate_units.py /path/to/units_Gen.csv --limit 3
python3 translate_units.py /path/to/units_John.csv
python3 translate_units.py --lookup 1:3 --book Gen
python3 -m unittest discover -s tests -v
```

The default `codex` backend calls `codex exec` once per unit. Each response contains the complete translation plus its verse-linked segments and notes. It uses the model selected by your Codex CLI configuration; optionally choose another with `--codex-model MODEL`. The CLI runs ephemerally in a read-only sandbox and must already be signed in to your ChatGPT account.

The previous API-key backend remains available explicitly:

```bash
OPENAI_API_KEY=... python3 translate_units.py /path/to/units_Gen.csv --backend api
```

That backend uses the OpenAI API model selected by `--model` and API billing/credits, separately from a ChatGPT subscription. `--index-model` applies only to this backend.

Results are persisted in `translations.sqlite` (or a custom `--db`). It stores the full translation, passage spans, and linked notes. The pipeline resumes previous completed runs.

**Default backend:** Codex CLI, with reasoning effort `low`; override with `--reasoning-effort`. For `--backend api`, the default translation and indexing model is `gpt-6.1-terra`; override with `--model` and `--index-model`.

## Standalone Scripture app

Start the local browser app with `python3 standalone_app.py`, then open `http://127.0.0.1:8765`. The root opens the Reader, which places chapter text and its notes side by side on wide screens and stacks them on narrow screens. The translation service is at `/translation`; enter a reference such as `Gen 1 1-5`, `Ps 22-23` (whole chapters), or `Phil 4:1-5:1`. Its result cards can invalidate and re-query an individual translation unit. The service downloads and caches the original-language source, creates and stores book-wide unit boundaries using the segmenter's Hebrew or Greek edition rules, then translates only missing complete units through the same Sign in with ChatGPT OAuth and Responses API flow used by DailySoulcraft's Scripture tab. It stores boundaries and translations in `translations.sqlite`. The OAuth profile is kept in a user-only permissions file under `scripture_app_data`. Hebrew boundaries use OSHB manuscript divisions and the segmenter's size fallback; Psalms remain one chapter per unit under 450 Hebrew words, while longer chapters are split at verse boundaries. Psalm 119 remains split into its 22 Hebrew-alphabet stanzas. An OpenLXX comparison is used only if you configure it in the generator, since the app does not assume a local OpenLXX database.

## Offline reader site and Android app

Run `python3 build_reader_site.py` to export the current configured reader content as a static site in `reader_site/`. That directory can be hosted on a static web host. It contains only the reader and no translation-service link or route.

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

## Troubleshooting HTTP 429

For the API backend, an HTTP 429 can indicate either temporary request/token rate limiting **or** exhausted credits / an enforced account, project, or key spend cap. The program examines the API's `error.code` and `error.type`: quota/billing limits halt the run immediately and preserve existing database progress; genuine rate limits use `Retry-After` or bounded exponential backoff with jitter. Check https://platform.openai.com/settings/organization/limits and https://platform.openai.com/settings/organization/billing/overview for the cause. To reduce repeated short-term rate limits, run with `--delay 10` (seconds between units), or lower the number of units with `--limit 3`. The Codex backend uses one CLI task per unit; the API backend makes two calls, one to translate and one to index.
