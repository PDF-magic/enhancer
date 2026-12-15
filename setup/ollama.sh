#!/usr/bin/env bash

set -euo pipefail

if ! command -v ollama >/dev/null 2>&1; then
    printf 'Ollama is not installed. Install it before running this setup.\n' >&2
    exit 1
fi

# Install the specialist extractor and both local evidence-preserving reviewers.
ollama pull deepseek-ocr:latest
ollama pull gemma4:26b
ollama pull gemma4:31b

printf '%s\n' 'Installed the local OCR review models:'
ollama list | grep -E '^(deepseek-ocr|gemma4:)' || true
