#!/usr/bin/env bash
set -euo pipefail

repo_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
venv="$repo_dir/.venv-paddleocr"
python="$venv/bin/python"
packages=('paddlepaddle==3.3.1' 'paddleocr[doc-parser]==3.8.0')

if "$python" -c 'from importlib.metadata import version; assert version("paddlepaddle") == "3.3.1" and version("paddleocr") == "3.8.0"; from paddleocr import PaddleOCRVL' >/dev/null 2>&1; then
    exit 0
fi

if command -v uv >/dev/null 2>&1; then
    if [[ ! -x "$python" ]]; then
        uv venv --python 3.12 "$venv"
    fi
    uv pip install --python "$python" "${packages[@]}"
else
    if [[ ! -x "$python" ]]; then
        if ! command -v python3.12 >/dev/null 2>&1; then
            printf 'Install uv or Python 3.12 to set up PaddleOCR-VL.\n' >&2
            exit 1
        fi
        python3.12 -m venv "$venv"
    fi
    "$python" -m pip install "${packages[@]}"
fi
