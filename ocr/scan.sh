#!/usr/bin/env bash

set -euo pipefail

usage() {
    cat <<'EOF'
Usage: ./ocr/scan.sh INPUT.pdf [OUTPUT.pdf] [--skip-text|--force-ocr] [--ai-review] [--extract-model MODEL] [--review-model MODEL] [--adaptive-review|--no-adaptive-review] [--advanced-review-model MODEL] [--review-similarity FRACTION] [--endpoint URL] [metadata options]

Create a searchable, tagged PDF from an English-language scanned PDF. If
OUTPUT.pdf is omitted, the output is written beside the input as
INPUT-enhanced-ocr.pdf. A plain-text sidecar and JSON tagging report are
written beside the output for searching and review. OCR lines are grouped into
logical paragraphs, and likely section headings are tagged as H1 or H2.
Use --skip-text for mixed documents to preserve pages that already have text.
Use --force-ocr to replace the text layer on every page, including existing OCR.
Use --ai-review to extract with PaddleOCR-VL and review with installed Ollama models.
Use --extract-model and --review-model to override either stage.
AI review routes difficult pages to a second installed reviewer when available.
Use --no-adaptive-review to use a single reviewer.
Set PDF_MAGIC_PERFORMANCE=background, balanced, or maximum (default: background).
Use --source-url URL to preserve the original document link in PDF metadata.
Add optional --title, --author, --description, --tags (or --keywords),
--publisher, --rights, --language, and --identifier values during enhancement.

Install the required tools on macOS with:
  brew install ocrmypdf
EOF
}

if [[ $# -lt 1 ]]; then
    usage >&2
    exit 2
fi

input=$1
shift
requested_output=""
if [[ $# -gt 0 && "$1" != --* ]]; then
    requested_output=$1
    shift
fi
ocr_options=()
case "${PDF_MAGIC_PERFORMANCE:-background}" in
    background) ocr_options+=(--jobs 2); export OMP_THREAD_LIMIT=1; priority=10 ;;
    balanced) ocr_options+=(--jobs 4); export OMP_THREAD_LIMIT=1; priority=5 ;;
    maximum) priority=0 ;;
    *) printf 'Invalid PDF_MAGIC_PERFORMANCE.\n' >&2; exit 2 ;;
esac
# Lower CPU scheduling priority for this pipeline and its child processes.
# Do not change Ollama's hardware backend or modify a shared Ollama service.
if (( priority > 0 )); then
    renice -n "$priority" -p "$$" >/dev/null 2>&1 || true
fi
metadata_options=()
review_options=()
ollama_endpoint_options=()
extract_model="PaddlePaddle/PaddleOCR-VL-1.8"
ocr_mode=""
ai_review=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --skip-text|--force-ocr)
            if [[ -n "$ocr_mode" ]]; then
                printf 'Select only one OCR mode.\n' >&2
                exit 2
            fi
            ocr_mode=$1
            ocr_options+=("$1")
            ;;
        --ai-review) ai_review=true ;;
        --adaptive-review) review_options+=("$1"); ai_review=true ;;
        --no-adaptive-review) review_options+=("$1") ;;
        --extract-model|--review-model|--advanced-review-model|--review-similarity|--endpoint)
            if [[ $# -lt 2 || -z "$2" || "$2" == --* ]]; then
                printf "Provide a value after %s.\n" "$1" >&2
                exit 2
            fi
            review_options+=("$1" "$2")
            if [[ "$1" == --extract-model ]]; then extract_model=$2; fi
            if [[ "$1" == --endpoint ]]; then ollama_endpoint_options=("$1" "$2"); fi
            if [[ "$1" == --advanced-review-model ]]; then ai_review=true; fi
            shift
            ;;
        --source-url)
            if [[ $# -lt 2 || -z "$2" || "$2" == --* ]]; then
                printf 'Provide a URL after --source-url.\n' >&2
                exit 2
            fi
            metadata_options+=(--source-url "$2")
            shift
            ;;
        --title|--author|--description|--keywords|--tags|--publisher|--rights|--language|--identifier)
            if [[ $# -lt 2 || -z "$2" || "$2" == --* ]]; then
                printf "Provide a value after %s.\n" "$1" >&2
                exit 2
            fi
            metadata_options+=("$1" "$2")
            shift
            ;;
        *) usage >&2; exit 2 ;;
    esac
    shift
done

if [[ ! -f "$input" ]]; then
    printf 'Input PDF not found: %s\n' "$input" >&2
    exit 1
fi

input_dir=$(dirname -- "$input")
input_name=$(basename -- "$input")
input_stem=${input_name%.*}
output=${requested_output:-"$input_dir/$input_stem-enhanced-ocr.pdf"}
output_stem=${output%.*}
sidecar="$output_stem.txt"
tagging_report="$output_stem.tagging.json"
review_report="$output_stem.review.jsonl"

if [[ "$input" == "$output" ]]; then
    printf 'Input and output must be different files.\n' >&2
    exit 1
fi

for path in "$output" "$sidecar" "$tagging_report"; do
    if [[ -e "$path" ]]; then
        printf 'Refusing to overwrite existing file: %s\n' "$path" >&2
        exit 1
    fi
done
if "$ai_review" && [[ -e "$review_report" ]]; then
    printf 'Refusing to overwrite existing file: %s\n' "$review_report" >&2
    exit 1
fi

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo_dir=$(CDPATH= cd -- "$script_dir/.." && pwd)
tagger="$script_dir/tag.py"

if [[ ! -f "$tagger" ]]; then
    printf 'PDF tagging script not found: %s\n' "$tagger" >&2
    exit 1
fi

required_commands=(qpdf)
if ! "$ai_review"; then required_commands+=(ocrmypdf); fi
for command_name in "${required_commands[@]}"; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        printf 'Required command not found: %s\n' "$command_name" >&2
        printf 'Install the OCR tools with: brew install ocrmypdf\n' >&2
        exit 1
    fi
done

# Prefer the Enhancer's own isolated Python dependencies when installed.
# Keep the prior interpreter discovery for existing standalone installations.
venv_python="$repo_dir/.venv/bin/python"
if [[ -e "$venv_python" || -L "$venv_python" ]]; then
    if [[ ! -x "$venv_python" ]] || ! "$venv_python" -c 'import pikepdf' >/dev/null 2>&1; then
        printf 'PDF Enhancer virtual environment needs repair: %s\n' "$venv_python" >&2
        printf 'Run %s/setup/python.sh to install its dependencies.\n' "$repo_dir" >&2
        exit 1
    fi
    tagger_python=("$venv_python")
else
    # With no project venv, support preexisting Python and OCRmyPDF environments.
    tagger_python=(python3)
    if ! "${tagger_python[@]}" -c 'import pikepdf' >/dev/null 2>&1 && command -v ocrmypdf >/dev/null 2>&1; then
        ocrmypdf_shebang=$(head -n 1 "$(command -v ocrmypdf)")
        if [[ "$ocrmypdf_shebang" == '#!'* ]]; then
            read -r -a tagger_python <<< "${ocrmypdf_shebang:2}"
        else
            tagger_python=()
        fi
    fi
    if (( ${#tagger_python[@]} == 0 )) || \
        ! "${tagger_python[@]}" -c 'import pikepdf' >/dev/null 2>&1; then
        printf 'No Python with pikepdf found; run %s/setup/python.sh.\n' "$repo_dir" >&2
        exit 1
    fi
fi

review_python=("${tagger_python[@]}")
if "$ai_review"; then
    # Fail before OCR or optional extractor setup if the configured server is unavailable.
    "${review_python[@]}" "$script_dir/review.py" --check-ollama ${ollama_endpoint_options[@]+"${ollama_endpoint_options[@]}"}
    # Upgrade older project environments to include the independent review renderer.
    if [[ "${review_python[0]}" == "$venv_python" ]] && ! "$venv_python" -c 'import pypdfium2, PIL' >/dev/null 2>&1; then
        /bin/bash "$repo_dir/setup/python.sh"
    fi
fi
if "$ai_review"; then
    if [[ "$extract_model" == "PaddlePaddle/PaddleOCR-VL-1.8" ]]; then
        printf 'PDF_MAGIC_PROGRESS paddleocr\n'
        /bin/bash "$repo_dir/setup/paddleocr.sh"
        extraction_python="$repo_dir/.venv-paddleocr/bin/python"
    else
        extraction_python="$repo_dir/.venv-ai-ocr/bin/python"
    fi
    /bin/bash "$repo_dir/setup/ai-ocr.sh" "$extraction_python"
    export PDF_MAGIC_AI_EXTRACT_MODEL="$extract_model"
    if (( ${#ollama_endpoint_options[@]} > 0 )); then
        export PDF_MAGIC_AI_ENDPOINT="${ollama_endpoint_options[1]}"
    else
        unset PDF_MAGIC_AI_ENDPOINT
    fi
fi

input_pages=$(qpdf --warning-exit-0 --show-npages "$input")
checkpoint=""
if "$ai_review"; then
    checkpoint=${PDF_MAGIC_REVIEW_CHECKPOINT:-}
fi
if [[ -n "$checkpoint" ]]; then
    mkdir -p -m 700 -- "$checkpoint"
    tagging_dir=$(mktemp -d "$checkpoint/work.XXXXXX")
else
    tagging_dir=$(mktemp -d "${TMPDIR:-/tmp}/ocr-pdf-tagging.XXXXXX")
fi
trap 'rm -rf -- "$tagging_dir"' EXIT

ocr_pdf="$output"
ocr_target="$output"
ocr_sidecar="$sidecar"
resume_review=()
if [[ -n "$checkpoint" ]]; then
    # Versioned AI checkpoint: never reuse a former Tesseract text layer.
    ocr_pdf="$checkpoint/ai-ocr-v1.pdf"
    if [[ -f "$ocr_pdf" ]] && { [[ ! -f "$checkpoint/ai-extractor-v1" ]] || [[ "$(cat "$checkpoint/ai-extractor-v1")" != "$extract_model" ]]; }; then
        printf 'AI OCR checkpoint belongs to a different extraction model; use a new checkpoint.\n' >&2
        exit 1
    fi
    ocr_target="$tagging_dir/ocr.pdf"
    ocr_sidecar="$tagging_dir/ocr.txt"
    review_report="$checkpoint/ai-review-v1.jsonl"
    resume_review=(--resume)
fi

# Adaptive Otsu thresholding recovered more faint and broken text in this
# archive's old Google Books scans than the default thresholding pass. OCR is
# rendered at 300 DPI. --force-ocr rasterizes pages to replace all existing
# text; other modes preserve source images. Optimization remains disabled.
if [[ ! -f "$ocr_pdf" ]]; then
    printf 'PDF_MAGIC_PROGRESS ocr %s\n' "$input_pages"
    if "$ai_review"; then
        # OCRmyPDF orchestrates rasterization and grafting; the explicit plugin
        # supplies all recognized text; corroborated positions can be layout-only.
        ai_mode=()
        if [[ -n "$ocr_mode" ]]; then ai_mode+=("$ocr_mode"); fi
        if [[ -n "${PDF_MAGIC_PAUSE_LEASE:-}" ]]; then
            printf 'PDF_MAGIC_CONTROL ready\n'
        fi
        PDF_MAGIC_OCR_PROGRESS=1 "$extraction_python" -m ocrmypdf \
            --plugin "$script_dir/ai-ocr-plugin.py" --ocr-engine none \
            --pdf-renderer fpdf2 --jobs 1 ${ai_mode[@]+"${ai_mode[@]}"} \
            --language eng --output-type pdf --optimize 0 --oversample 300 \
            --sidecar "$ocr_sidecar" --no-overwrite "$input" "$ocr_target"
        if [[ -n "$checkpoint" ]]; then
            printf '%s\n' "$extract_model" > "$checkpoint/ai-extractor-v1"
        fi
    else
        ocrmypdf \
            ${ocr_options[@]+"${ocr_options[@]}"} \
            --language eng \
            --output-type pdf \
            --optimize 0 \
            --oversample 300 \
            --tesseract-thresholding adaptive-otsu \
            --no-tesseract-downsample-large-images \
            --sidecar "$ocr_sidecar" \
            --no-overwrite \
            "$input" \
            "$ocr_target"
    fi
    if [[ -n "$checkpoint" ]]; then
        mv -- "$ocr_target" "$ocr_pdf"
    fi
fi

tagged_output="$tagging_dir/tagged.pdf"
initial_report="$tagging_report"
if "$ai_review"; then
    initial_report="$tagging_dir/initial.tagging.json"
fi

"${tagger_python[@]}" "$tagger" \
    "$ocr_pdf" \
    "$tagged_output" \
    --report "$initial_report" \
    --reported-input "$input" \
    --reported-output "$output" ${metadata_options[@]+"${metadata_options[@]}"}

if "$ai_review"; then
    printf 'PDF_MAGIC_PROGRESS review %s\n' "$input_pages"
    "${review_python[@]}" "$script_dir/review.py" \
        "$tagged_output" "$initial_report" "$review_report" --primary-extraction --extract-model "$extract_model" ${resume_review[@]+"${resume_review[@]}"} ${review_options[@]+"${review_options[@]}"}
    reviewed_output="$tagging_dir/reviewed.pdf"
    printf 'PDF_MAGIC_PROGRESS finalizing\n'
    "${tagger_python[@]}" "$tagger" \
        "$ocr_pdf" "$reviewed_output" \
        --review "$review_report" \
        --report "$tagging_report" \
        --reported-input "$input" \
        --reported-output "$output" ${metadata_options[@]+"${metadata_options[@]}"}
    tagged_output="$reviewed_output"
fi

# OCRmyPDF's sidecar omits skipped pages. Build it from the tagging report so
# preserved embedded text remains searchable in the exported plain text too.
word_count=$("${tagger_python[@]}" - "$tagging_report" "$sidecar" <<'PYTEXT'
import json
from pathlib import Path
import sys

report = json.loads(Path(sys.argv[1]).read_text())
blocks = [block["text"] for block in report["blocks"] if block["type"] != "artifact"]
text = "\n\n".join(blocks)
if blocks:
    Path(sys.argv[2]).write_text(text + "\n")
else:
    Path(sys.argv[2]).touch(exist_ok=True)
print(len(text.split()))
PYTEXT
)

qpdf --warning-exit-0 --check "$tagged_output"
output_pages=$(qpdf --warning-exit-0 --show-npages "$tagged_output")

if [[ "$input_pages" != "$output_pages" ]]; then
    printf 'Page-count mismatch: input=%s output=%s\n' \
        "$input_pages" "$output_pages" >&2
    exit 1
fi

if [[ -n "$checkpoint" ]]; then
    cp -- "$review_report" "$output_stem.review.jsonl"
fi
mv -f -- "$tagged_output" "$output"

printf 'Created searchable PDF: %s\n' "$output"
printf 'Created OCR text sidecar: %s\n' "$sidecar"
printf 'Created tagging report: %s\n' "$tagging_report"
printf 'Verified pages: %s\n' "$output_pages"
printf 'Recognized word tokens: %s\n' "$word_count"
printf '%s\n' \
    'OCR remains an unverified aid; confirm names, numbers, and tables against the scan.'
