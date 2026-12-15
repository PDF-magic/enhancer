#!/usr/bin/env bash
set -euo pipefail

# OCRmyPDF 17 exposes an engine-neutral OCR tree and plugin hook.
python=$1
if [[ ! -x "$python" ]]; then
    python3 -m venv "$(dirname "$(dirname "$python")")"
fi
if ! "$python" -c 'from importlib.metadata import version; assert version("ocrmypdf") == "17.15.1"; from ocrmypdf import OcrElement, OcrClass, BoundingBox' >/dev/null 2>&1; then
    if command -v uv >/dev/null 2>&1; then
        uv pip install --python "$python" 'ocrmypdf==17.15.1'
    else
        "$python" -m pip install 'ocrmypdf==17.15.1'
    fi
fi
# Load the renderer and its native font dependencies before extracting pages.
"$python" -c 'from ocrmypdf import OcrElement, OcrClass, BoundingBox; from ocrmypdf.fpdf_renderer import Fpdf2MultiPageRenderer'
