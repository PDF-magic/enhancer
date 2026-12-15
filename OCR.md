# OCR and tagged PDF workflow

These tools create reproducible searchable, structured, and losslessly
compressed derivatives of scanned PDFs without replacing the source.

## Python environment

Install the Enhancer's isolated Python dependencies once:

```sh
./setup/python.sh
```

This creates `.venv/` at the repository root with `pikepdf` and Pillow.
The OCR and compression scripts prefer `.venv/bin/python` for tagging, local AI
review, and metadata helpers. Existing standalone installations without this
environment can still use Python with the required packages, including the
interpreter bundled with OCRmyPDF. An incomplete project venv produces an error
instead of silently using an unrelated global interpreter.

The browser viewer's native-host installer also initializes this environment
when an Enhancer checkout supplies `setup/python.sh`. OCRmyPDF and qpdf
remain separate system executables, typically installed using Homebrew.

## Create searchable OCR

Run the OCR, paragraph grouping, table-block classification, and heading
tagging without replacing the source:

```sh
./ocr/scan.sh SOURCE.pdf NEW-OCR.pdf
```

To rebuild every page's text, including pages with existing OCR or digital text,
and apply the local AI review in one run:

```sh
./ocr/scan.sh SOURCE.pdf NEW-AI-OCR.pdf --force-ocr --ai-review
```

AI-assisted OCR uses PaddleOCR-VL 1.8 to create the primary searchable text
layer from page images and layout boxes. OCRmyPDF handles page rasterization
and PDF grafting using Enhancer's custom AI recognition plugin, not Tesseract.
Ollama then reviews the AI-produced blocks against the original page images.
Ordinary OCR without `--ai-review` retains Tesseract. With no explicit reviewer,
Enhancer discovers compatible installed Ollama models. Only if the server
reports an entirely empty model catalog does Enhancer download the recommended
default, `gemma4:26b`.
Existing models (including text-only models) are never a reason to download a
default. Explicit Ollama model selections are respected without substitution.
Enhancer does not override model context, generation, thinking, or residency
settings.
The default extractor is [PaddleOCR-VL 1.8](https://huggingface.co/PaddlePaddle/PaddleOCR-VL-1.8).
Use `--extract-model MODEL` for a different installed Ollama vision model
capable of returning structured text and normalized layout boxes, or
`--review-model MODEL` for a different reviewer. PaddleOCR supplies region
boxes; within a multiline region, line and word positions are approximated
from its text and region extent, not represented as exact model-detected
word boxes. Reviewers must support structured JSON responses.

### Adaptive page review

Use your existing Ollama installation:

```sh
./setup/ollama.sh
./ocr/scan.sh SOURCE.pdf NEW-AI-OCR.pdf --force-ocr --ai-review
```

Automatic selection orders reported local vision models by installed size,
using the smallest as the standard reviewer and the largest as the optional
advanced reviewer. Size is only a rough resource proxy, not a quality rating.
With only one compatible model, review uses that model throughout. Explicit
`--review-model` selection uses a single reviewer unless `--adaptive-review`
or `--advanced-review-model MODEL` is also provided. Use
`--no-adaptive-review` to disable escalation. Older servers without capability
metadata can be used by explicitly specifying compatible models.
Enhancer supplies the same evidence-preserving system prompt to every reviewer.
The same options work with `ocr/review.py`. The endpoint defaults to
`OLLAMA_HOST` (or localhost:11434); `--endpoint URL` overrides it with a full
Ollama chat URL. `--review-similarity` changes the minimum normalized transcript
agreement (default 0.97).

Pages with transcript disagreement, missing extraction, table blocks,
possible overlapping columns, unreadable characters, ambiguous tildes, or
protected-token discrepancies go directly to advanced review. Incomplete,
invalid, low-confidence, text-removal, or protected-change decisions from
standard review are discarded and retried once with the advanced reviewer.
The existing evidence validation still applies to the final decisions.
JSONL records identify the final model, routing reasons, and attempted models.
Requests remain sequential; Ollama manages model residency. The heuristics
are conservative proxies, not direct measurements of scan blur or handwriting,
and should be calibrated with representative pages before production use.

This is the workflow used by the viewer's Enhance button. Force OCR rasterizes
pages and replaces existing text in the new copy; the source remains unchanged.
The AI pass reviews all pages with recognized blocks, applies reviewed text and
tags, and writes a `.review.jsonl` alongside the PDF, text, and tagging report.
Both viewer enhancement modes use this OCR and AI review workflow, including
for PDFs with existing text. Previously enhanced copies without AI review are
not reused from the viewer's enhancement cache.

Optionally add or override descriptive metadata while enhancing:

```sh
./ocr/scan.sh SOURCE.pdf NEW-OCR.pdf \
  --title "Example Title" \
  --description "A summary of the document" \
  --tags "finance, investing" \
  --language en-US
```

The original authoring application is preserved as Creator where available;
the person or organization belongs in Author and `dc:creator`. Descriptions
map to PDF Subject and `dc:description`; tags to PDF Keywords,
`pdf:Keywords`, and Dublin Core `dc:subject`. Other optional fields include
`--author`, `--publisher`, `--rights`, and `--identifier`. Missing descriptive
values are not guessed. The compress-and-tag workflow accepts these options too.

The command refuses to overwrite files. It writes a searchable PDF, a text
sidecar, and a JSON report containing every classified block. Body paragraphs
use `P`; document parts/chapters/appendices use `H1`; primary sections use `H2`;
lettered, numbered, lowercase, and parenthesized Roman levels may use `H3` through
`H6`; and table-like regions use `Div` so table labels are not promoted to
headings. A deeper prefix style is enabled only when it recurs on at least two
pages, preventing one-off list items from inventing a document hierarchy.
Recognized headings also become nested PDF bookmarks with page destinations,
so the viewer can show its section navigator for the enhanced copy. The final
bookmarks use the AI-reviewed heading text and levels when AI review is enabled.

## Create a much smaller derivative

To rebuild paragraph copy text in an already tagged PDF, use:

```sh
python3 ocr/tag.py TAGGED.pdf RETAGGED.pdf --retag
```

This replaces text structure tags and paragraph `/ActualText`, preserves existing
bookmarks and metadata, and leaves drawing instructions intact. Decorative
vector Form objects are skipped when selecting a text layer. Native font runs
are joined before paragraph detection, preserving printed hard hyphens.
Clipboard behavior still depends on the PDF viewer honoring `/ActualText`.

Create a new losslessly optimized derivative, then apply the same structure
tags:

```sh
./compression/tagged.sh EXISTING-OCR.pdf NEW-COMPACT.pdf
```

The source is never edited. A compression report records byte counts and the
tagging report records block decisions. Compression recompresses the existing
predicted Flate streams at zlib level 9 and generates object streams. It does not
convert color, resample images, or use JPEG. Every decoded image is SHA-256
checked before and after optimization, and the command fails if any image
differs. This scan is already losslessly compressed, so the remaining strict
lossless reduction is limited; materially smaller derivatives require lossy
image encoding.

## Set up and run the local AI review

If Ollama is not installed on the intended inference host, download it from
[ollama.com/download](https://ollama.com/download). Open Ollama or run
`ollama serve` before using AI review. A reachable server configured through
`OLLAMA_HOST` or `--endpoint` needs no local Ollama installation. Ordinary
non-AI OCR does not require Ollama.

Check the configured server with `./setup/ollama.sh`. If it has no models,
this downloads the recommended default; otherwise it leaves every installed
model alone. If none of the existing models support vision, choose or install
a compatible model yourself. AI review checks server availability before OCR.
The default PaddleOCR runtime and the isolated OCRmyPDF plugin environment
are prepared automatically by the scan wrapper; PaddleOCR downloads its
weights on first use. A custom Ollama extractor uses an isolated environment
without PaddleOCR. Primary AI extraction runs once per page; the review
pass uses the existing text blocks and page image without duplicating the
extractor call. Transcript-agreement routing is only used when an independent
extractor transcript is available. Versioned AI checkpoints cannot reuse
legacy Tesseract output.
The review instructions are bundled in `ocr/review-prompt.txt` and supplied
with each structured review request. Advanced inference runs when routing
requires it.

Review all page images and initial blocks. The output is JSONL so an interrupted
long run can resume without losing completed pages:

```sh
.venv-paddleocr/bin/python ./ocr/review.py \
  INITIAL-TAGGED.pdf \
  INITIAL-TAGGED.tagging.json \
  REVIEW-v1.jsonl
```

Resume an interrupted review with `--resume`. Test a page range first with
`--pages 45-50`.

Apply the review while creating another new compressed version:

```sh
./compression/tagged.sh \
  EXISTING-UNTAGGED-OCR.pdf \
  NEW-AI-REVIEWED-COMPACT.pdf \
  REVIEW-v1.jsonl
```

The AI prompt treats names, initials, corporate names, dates, references,
quantities, currency, percentages, and table values as protected evidence. A
changed protected token is rejected unless the review supplies image-specific
evidence at confidence 0.98 or higher. The scan remains authoritative.

Transcription preserves visibly printed typos and grammatical errors verbatim,
without spellchecking or adding `[sic]`. The AI may repair recognition errors
when the image shows different characters, but an obvious intended spelling is
not a reason to change the source. A deterministic guard restores small spelling
substitutions (up to two character edits, or one for three-letter words) from
the initial OCR unless independent raster recognition and the specialist
transcript corroborate the replacement. The reviewer renders each page and runs
Tesseract TSV locally to collect actual per-word scores (0–1); they describe the
observed raster word, not the original OCR engine's confidence or a calibrated
probability. Each source word's original offset, observed word, score, and
specialist word are recorded in the saved review's `word_ocr` field. Unique
two-sided word context is required for alignment; ambiguous, missing, split,
or unscored words cannot authorize corrections. A small correction requires
exact agreement of the two recognizers, a Tesseract score of at least 0.95,
and reviewer confidence of at least 0.98. Missing Tesseract, skipped extraction,
and older reviews fall back to the conservative spelling guard. No model can
supply its own OCR scores. Protected-token and punctuation checks still apply.
When primary AI extraction is enabled, the review pass deliberately does not
repeat extraction; there is no independent specialist transcript in that mode.
Raster scores alone cannot authorize small spelling substitutions, so the guard
retains uncertain source spellings in that case.
Printed typos may still be normalized by multiple recognizers, so compare
important passages with the scan; this policy cannot recover omitted text.
Layout cleanup and larger OCR repairs remain available to the reviewer.

### Compare historical OCR results

Run the old and new OCR pipelines on the same scan with identical extraction
and review settings. For a manually transcribed page or passage, compare the
matching baseline and candidate text with:

```sh
python3 ocr/compare.py reference.txt baseline.txt candidate.txt
```

The comparison reports case- and punctuation-sensitive word errors and error
rates against the transcription. Use reference text that retains printed
typos exactly; do not use an OCR layer as ground truth. Compare like-for-like
page ranges and keep source scans unchanged.

Date-shaped OCR errors are also corrected during tagging: an `I`, `l`, or
`|` in the day of an explicit written month/day/four-digit-year date (for
example `Dec. I, 1994`) is converted to `1` only if the resulting date is
calendar-valid. Standalone Roman numerals, dates without a numeric year, and
other numbers are not changed. Every substitution is recorded with its block
and page in `ocr_date_corrections` in the tagging report. Corrections appear
in the exported text and the derivative PDF's paragraph `/ActualText`;
scanned page images and source files are untouched. Because this narrow
normalization relies on syntax, readers should still check consequential dates
against the scan. No attempt is made to verify or alter release numbers.

Word-internal tildes such as `self~regulatory` are flagged for image review.
A tilde becomes a hyphen only with per-character visual evidence and both
character and block confidence of at least 0.98. Ambiguous marks and legitimate
tildes are retained; there is no global substitution. Rejected changes appear
in the tagging report's `review_warnings`. Older saved reviews that change a
tilde need to be regenerated to supply this evidence. Accepted corrections are
written to the derivative's paragraph `/ActualText`; page drawing instructions
and the source PDF remain unchanged.

### Optional real-model OCR stress test

The ordinary CI suite replays measured historical evidence without downloading
model weights. For a real comparison, run the opt-in stress harness on a machine
with OCRmyPDF, qpdf, Tesseract, Ghostscript, the Enhancer dependencies, and a
running local Ollama instance with the selected vision reviewers available.
It invokes the actual scan pipeline twice on an identical page subset: baseline
Tesseract OCR, then AI OCR with the configured extractor and reviewer(s). The
default extractor is PaddleOCR-VL; explicit model overrides are supported.

For the previously measured 1973 bound volume (PDF page 710, printed page 59):

```sh
python3 ocr/stress.py "/path/to/1973 Housing Proposals.pdf" \
  --pages 710 --output-dir /tmp/ocr-stress-1973 \
  --require-phrase "floundernig" \
  --require-phrase "through consideration"
```

For the original July 1973 clearing-agency hearing, select the PDF page indices
containing the printed anomalies and supply a hand-verified transcription of
exactly those pages:

```sh
python3 ocr/stress.py "/path/to/1973 Reg of CAs and TAs.pdf" \
  --pages 1-3 --output-dir /tmp/ocr-stress-clearing \
  --reference /path/to/transcription-pages-1-3.txt
```

The page range above is illustrative, not a verified location of those typos.
The scans themselves are not committed; see TODO.md for their source links and
the measured volume's checksum. The existing embedded OCR is not ground truth
and is not reused by the forced-OCR benchmark.

The harness retains both derivative PDFs, sidecars, review JSONL, logs, and a
results.json report with runtimes, source SHA-256, actual selected models,
word-score coverage, per-page word counts and review coverage, and exact
printed-phrase counts. The report maps subset page numbers back to the source
PDF indices. With a manual reference, it records the transcription's SHA-256,
measures word errors, and fails if AI review worsens them. It also fails on
missing required phrases, absent review decisions, unreviewed blocks, missing
raster scores on any text-bearing page, duplicate or invalid review records,
or pages that lose all candidate text. Blank pages do not require review.
A phrase-only run is a targeted
preservation check, not an accuracy benchmark. No model-heavy test runs on
ordinary GitHub-hosted CI; CI tests the harness itself using simulated commands.
