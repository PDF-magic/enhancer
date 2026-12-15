#!/usr/bin/env bash
set -euo pipefail

# Install only Enhancer's Python dependencies; Homebrew manages the OCR binaries.
repo_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
venv_python="$repo_dir/.venv/bin/python"
if [[ ! -x "$venv_python" ]]; then
    bootstrap_python="${PDF_MAGIC_BOOTSTRAP_PYTHON:-python3}"
    if ! command -v "$bootstrap_python" >/dev/null 2>&1; then
        printf 'Python 3 is required to create the Enhancer virtual environment.\n' >&2
        exit 1
    fi
    "$bootstrap_python" -m venv "$repo_dir/.venv"
fi
if ! "$venv_python" -c 'import pikepdf, PIL, pypdfium2' >/dev/null 2>&1; then
    "$venv_python" -m pip install --disable-pip-version-check pikepdf Pillow pypdfium2
fi
"$venv_python" -c 'import pikepdf, PIL, pypdfium2'
printf 'PDF Enhancer Python environment ready: %s\n' "$venv_python"
