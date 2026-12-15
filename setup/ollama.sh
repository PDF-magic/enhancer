#!/usr/bin/env bash

set -euo pipefail

repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if ! command -v python3 >/dev/null 2>&1; then
    printf 'Python 3 is required to check Ollama; run %s/setup/python.sh first.\n' "$repo_dir" >&2
    exit 1
fi

# Use the server API so an existing remote server works without a local CLI.
# Only an empty model catalog permits a default model download.
exec python3 "$repo_dir/ocr/review.py" --setup-ollama "$@"
