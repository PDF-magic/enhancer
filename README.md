# PDF Magic Enhancer

Create searchable, structured, and losslessly optimized PDF derivatives from
scanned documents, or export books from supported online readers. Enhancer
combines conventional OCR, local AI-assisted recognition and review, PDF
structure tagging, descriptive metadata, and compression without overwriting
the source document.

[Quick start](#quick-start) · [Web toolbench](#web-toolbench) · [PDF enhancement](#ocr-ai-recognition-and-pdf-enhancement) · [Additional tools](#additional-tools) · [OCR reference](OCR.md)

---

## Quick start

### 1. Install dependencies

On macOS, install the PDF processing tools and initialize the isolated Python
environment from the repository root:

```sh
brew install ocrmypdf qpdf
./setup/python.sh
```

### 2. Choose a workflow

| Workflow | Command |
| --- | --- |
| [Ordinary OCR and tagging](#ordinary-ocr) | `./ocr/scan.sh SOURCE.pdf SEARCHABLE.pdf` |
| [AI OCR and review](#ai-ocr-and-adaptive-review) | `./ocr/scan.sh SOURCE.pdf REVIEWED.pdf --force-ocr --ai-review` |
| [Lossless compression and tagging](#lossless-compression-and-structure-tagging) | `./compression/tagged.sh SEARCHABLE.pdf COMPACT.pdf` |
| [Browser command builder](#web-toolbench) | `npm run serve` |

> [!TIP]
> Ordinary OCR uses Tesseract and requires neither Ollama nor PaddleOCR.
> AI OCR requires a reachable Ollama server for review and prepares its own
> recognition environment.

Book export and reference downloads are documented under
[Additional tools](#additional-tools). For detailed OCR setup and options, see
[OCR.md](OCR.md).

## Web toolbench

The dependency-free [web interface](web/index.html) keeps Google Books and Internet Archive export,
ordinary OCR, AI OCR and review, and compression in separate reusable modules. Each panel
validates its own inputs and builds the corresponding local CLI command.

**Choose input files by clicking the drop zone or dragging them into it.**
Supported inputs include PDF scans, JSON tagging reports, and JSONL AI reviews.
The localhost Python web server streams an unmodified copy into
`.pdfmagic-uploads/` and substitutes the staged path into the built command.
No manual file path is needed for inputs. You can delete this ignored staging
directory when the imports are no longer needed.

> [!NOTE]
> The upload endpoint is bound to `127.0.0.1` and rejects cross-origin
> requests. Selected documents are staged on the computer running the local
> server. A static deployment (for example, Netlify) can display the toolbench
> but cannot provide this local upload endpoint. The interface builds commands
> for Terminal; it does not execute PDF processing or book captures itself.

```sh
npm run serve
```

Open [localhost:4173](http://localhost:4173) in a browser. On macOS, **double-click
[`Launch PDF Magic.command`](Launch%20PDF%20Magic.command)** in Finder to start
the local server and automatically open the site in your default browser.
Alternatively, run `npm run open` from the repository root. If the
upload-capable server is already listening on port 4173, the launcher opens
that instance instead of starting another. If an older static server occupies
the port, stop it with Control-C before relaunching. The launcher binds its
new server to localhost; leave its Terminal window open to keep the server running.

The interface follows the system appearance by default. Use the **Dark mode /
Light mode** button in the top-right corner to override it; the preference is
saved in your browser.

## OCR, AI recognition, and PDF enhancement

### Ordinary OCR

Use `./ocr/scan.sh SOURCE.pdf SEARCHABLE.pdf` for conventional English-language
Tesseract recognition, paragraph grouping, heading detection, structure tags,
and nested PDF bookmarks. Use `--skip-text` for mixed documents to preserve
pages with existing text, or `--force-ocr` to rasterize pages and rebuild their
text layer in the derivative. The scan writes a searchable PDF, a plain-text
sidecar (`.txt`), and a tagging report (`.tagging.json`).

### AI OCR and adaptive review

```sh
./setup/ollama.sh
./ocr/scan.sh SOURCE.pdf REVIEWED.pdf --force-ocr --ai-review
```

AI OCR uses PaddleOCR-VL 1.8 for primary recognition and layout extraction by
default. OCRmyPDF handles rasterization and text-layer assembly through the
custom recognition plugin. For merged or sloped text lines, optional Tesseract
word positions can improve text selection when they match the AI transcript;
Tesseract never supplies the exported words. If unavailable or unreliable, the
plugin keeps its raster-based positions. The separate Ollama review pass checks
the recognized blocks against page images. Set
`--extract-model MODEL` to select a compatible Ollama vision extractor, or
`--review-model MODEL` to select a reviewer explicitly.

Automatic review uses compatible installed vision models and can escalate
challenging pages to an advanced reviewer. A single compatible model is
sufficient; `--no-adaptive-review` disables escalation. Use `OLLAMA_HOST` or `--endpoint URL` to select the inference server.
The AI workflow also writes a `.review.jsonl` report documenting review
results, model choices, and routing reasons.

> [!IMPORTANT]
> The recommended `gemma4:26b` model is downloaded automatically only when
> the configured server reports an entirely empty model catalog. Existing
> models are not replaced.

> [!WARNING]
> Recognition and review remain heuristic. Verify important text, dates, and
> numbers against the original scan.

### Lossless compression and structure tagging

```sh
./compression/tagged.sh SEARCHABLE.pdf COMPACT.pdf
```

This workflow recompresses compatible image streams without changing decoded
pixels, creates object streams, and applies structure tags. It verifies the
before-and-after decoded image hashes and writes a `.compression.json` report
and a `.tagging.json` report. An optional third argument accepts a saved AI review JSONL file.

> [!NOTE]
> Lossless compression does not resample images or convert them to JPEG,
> so size reductions may be modest for already optimized documents.

See the [OCR workflow](OCR.md) for detailed setup, adaptive review, retagging,
and evidence-preservation behavior.

### Metadata and provenance

| Metadata | Preservation and enhancement |
| --- | --- |
| **Author** (`/Author`, `dc:creator`) | Recognizable signatures or large letterhead names, then existing author metadata, then the local user's full name or username. |
| **Creator** (`/Creator`, `xmp:CreatorTool`) | Retains original PDF Info and XMP values separately, even if they disagree or resemble an author name. |
| **Producer** (`/Producer`, `pdf:Producer`) | Preserves each original value and appends `; PDF Magic Enhancer` once; if missing, uses `PDF Magic Enhancer`. |

Name detection uses the searchable text and is heuristic.

The OCR and compress-and-tag enhancement workflows accept optional `--title`,
`--author`, `--description`, `--keywords` (alias `--tags`), `--publisher`,
`--rights`, `--language`, and `--identifier` values. Unspecified descriptive
fields retain source metadata rather than being invented. PDF Info Title,
Subject, and Keywords map to XMP `dc:title`, `dc:description`, and
`dc:subject`/`pdf:Keywords`, respectively. Publisher, rights, language, and
identifier are mapped into Dublin Core XMP, and language also sets PDF `/Lang`.
The web toolbench offers editable metadata fields.

Pass `--source-url URL` to `ocr/scan.sh` to store the original document
URL in the XMP `pdfmagic:href` property. Existing original URLs are retained
when processing an enhanced local copy again.

### Enhancement performance

Set `PDF_MAGIC_PERFORMANCE` before running `ocr/scan.sh`:

| Profile | Ordinary OCR workers | CPU priority | Delay between successful Ollama requests |
| --- | --- | --- | --- |
| `background` (default) | 2 | Lower | Up to 30 seconds |
| `balanced` | 4 | Moderately reduced | Up to 5 seconds |
| `maximum` | Automatic | Unchanged | None |

Background and balanced limit Tesseract to one thread per worker. These
profiles leave model selection, context windows, inference backend, and image
resolution unchanged. They do not impose a hard GPU or memory limit or
reconfigure the shared Ollama service.

---

## Additional tools

These utilities complement PDF enhancement by acquiring source documents and
local reference copies. They can be used independently of the OCR pipeline.

### Book export

Both exporters require Python, `img2pdf`, and Playwright with Chromium:

```sh
python3 -m pip install img2pdf playwright
python3 -m playwright install chromium
```

#### Google Play Books export

`export/google.py` captures the visible pages available through a Google
Play Books reader session and combines them into a PDF. It uses a persistent
browser profile so the user can sign in and retain reader access.

Export a volume by its Google Books ID:

```sh
python3 export/google.py BOOK_ID
```

By default, captures are written to `BOOK_ID-pages/` and the combined document
to `BOOK_ID.pdf`. The exporter resumes from existing captures, advances until
the reader stops, and removes the final reader-completion capture before PDF
assembly.

#### Internet Archive export

`export/archive.py` captures individual scans from Internet Archive's
BookReader, including books opened in two-page mode. It accepts an item ID or
the full details URL and uses the shared dependencies above.

```sh
python3 export/archive.py https://archive.org/details/transformationof00seli/mode/2up
```

Playwright opens a visible Chromium browser window. The exporter pauses and
waits for you before capturing anything:

1. In that browser window, sign in and borrow the book if required.
2. Open the reader and wait until the book's pages are visible.
3. Return to the Terminal window where you ran the command and press **Enter**
   to start exporting. Keep the browser open while the export runs.

Your login is saved for future runs.

> [!IMPORTANT]
> Only pages available to that reader session can be captured. The linked book
> has a restricted PDF download; this tool captures the reader rather than
> downloading that private file. Full-book export requires reader access to
> all scans.

Captures default to `transformationof00seli-archive-pages/` and the PDF to
`transformationof00seli.pdf`. Use `--output-dir` and `--output-pdf` to change
these. `--start 1 --end 10` exports an inclusive range of scan positions
(including covers and front matter, rather than printed page numbers).
Existing captures at those positions are reused on rerun. Keep each capture
directory dedicated to one book. All requested scans must succeed before the
PDF is assembled; if access or loading fails, captures remain for resuming.
Sign-in state is retained in the local `.internet-archive-browser` profile.

### Commission scraping and downloads

Utilities for retrieving publicly available documents from the Commission's
website for local research and reference.

#### Public comment files

`download/sec-comments.py` downloads PDF and HTML submissions listed for a
Commission file number, including proposed rules, concept releases, and
self-regulatory organization rule filings with supported comment indexes.
Public-comment PDFs, raw HTML comments, and meeting memoranda are stored in
separate directories.

Set an identifying User-Agent locally and provide the file number:

```sh
export SEC_USER_AGENT='Your Name your@email.com'
python3 download/sec-comments.py S7-27-15
```

If `SEC_USER_AGENT` is unset, the tool prompts for it in an interactive shell.
Use `--dry-run` to inspect the files and classifications without downloading.
Use `--index-url URL` to specify a comment index explicitly if its address
cannot be inferred from the file number. Existing valid files are reused
unless `--force` is supplied.

> [!NOTE]
> Use an identifying User-Agent and respect the Commission's automated-access
> policies. This utility currently supports comment indexes, not arbitrary
> website crawling.

---

## Development

Run the frontend tests and Python regressions from the repository root after
installing pytest and the relevant tool dependencies:

```sh
npm test
python3 -m pytest
```

### Repository layout

Run CLI commands from the repository root. Source files are grouped by feature:

| Directory | Purpose |
| --- | --- |
| [`ocr/`](ocr/) | Text recognition, tagging, metadata, reading order, and AI review |
| [`compression/`](compression/) | Lossless image compression and combined tagging |
| [`export/`](export/) | Book capture and PDF assembly |
| [`download/`](download/) | Commission scraping and document downloads |
| [`web/`](web/) | Browser toolbench |
| [`setup/`](setup/) | Local Python and Ollama setup |
| [`tests/`](tests/) | Regressions grouped by feature and web UI |
