# CI regression coverage

Routine checks run on Ubuntu and macOS (Apple Silicon), with Python 3.12 and
Node 22. The PDF suite uses pytest's repository-wide discovery configuration,
including the browser-based Google Books and Internet Archive fixture tests,
server tests, model metadata, and all existing OCR tests. Chromium runs
headlessly against local fixtures; real book access and credentials are not
needed. Python dependencies are cached by the Actions setup-python action.
No PaddleOCR or Ollama downloads occur in routine jobs.

Local commands (install Tesseract with English data, Ghostscript and qpdf
first):

    python -m pip install -r .github/ci/requirements.txt
    python -m playwright install chromium
    python .github/ci/run-tests.py
    npm test

The strict discovery runner rejects empty runs, unexpected skips, collection
skips, and expected failures. The only allowed skip is the existing full-book
retag test when PDF_MAGIC_BOOK is unset; set it to the original local book
to require that test as well. Synthetic fixtures additionally exercise
searchability, approximate word positions, source immutability, accessibility
tags, metadata, Unicode, navigation and pixel equality. Existing routing,
checkpoint, pause lease and failure tests remain in discovery.

The ordinary OCR fixture is rerun after the actual project setup script has
created its isolated environment. The setup script is invoked twice to check
idempotency. The OCRmyPDF plugin setup is also checked against an existing
Python installation. Source quality checks are deliberately focused on
correctness, syntax, error-level shell lint, dependency vulnerabilities and
high-confidence security findings, rather than enforcing a new formatting
style.

Real PaddleOCR and Ollama integrations are separate manual Actions workflows.
They provision the real runtimes and require successful recognized text with
searchable positioning, not simply a successful import or a skipped test.
The Ollama run explicitly pulls a small vision model on an isolated local
endpoint; it never relies on the recommended large default download.

Limitations: manual inference jobs require network access and may need more
CPU/RAM than a hosted runner provides. They cover primary recognition, not
the full live adaptive review pipeline or quality on historical scans.
The routine fixtures exercise adaptive routing with mocks, not model
quality, GPU behavior, or real third-party book sessions. The full-book
test and viewer-specific drag-selection checks require local material/manual
verification. Dependency resolution is not fully locked; the OCRmyPDF
version matches the application's setup script. The quality gate checks
ordinary Python dependencies, not every optional AI transitive dependency.
