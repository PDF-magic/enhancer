#!/usr/bin/env bash

set -euo pipefail

if ! command -v ollama >/dev/null 2>&1; then
    printf 'Ollama CLI is not installed. Install it locally or configure OLLAMA_HOST to use an existing server directly.\n' >&2
    exit 1
fi

# Inspect the configured service; never install models or change its settings.
printf '%s\n' 'Models on the configured Ollama server (AI review requires vision support):'
ollama list
