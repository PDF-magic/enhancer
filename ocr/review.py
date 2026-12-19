#!/usr/bin/env python3
"""Review OCR blocks against page images with local Ollama vision models."""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from collections import defaultdict
from contextlib import closing
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ocr.punctuation import tilde_candidates
from ocr.spelling import preserve_source_spellings
from ocr.word_confidence import attach_word_evidence, raster_words


DEFAULT_REVIEW_MODEL = "gemma4:26b"
PADDLEOCR_MODEL = "PaddlePaddle/PaddleOCR-VL-1.8"
OLLAMA_RETRY_DELAYS = (2, 5, 15, 30)


class OllamaRequestError(RuntimeError):
    """An Ollama failure that can be shown without a Python traceback."""


class OllamaInternalServerError(OllamaRequestError):
    """An HTTP 500 response that may be specific to a review batch."""


def ollama_endpoint() -> str:
    """Use the same configured server as the Ollama CLI."""
    host = os.environ.get("OLLAMA_HOST", "").strip() or "127.0.0.1:11434"
    if "://" not in host:
        host = "http://" + host
        parsed = urlsplit(host)
        if parsed.port is None:
            host = f"{parsed.scheme}://{parsed.netloc}:11434{parsed.path}"
    return host.rstrip("/") + "/api/chat"


def ollama_connection_help(endpoint: str) -> str:
    host = urlsplit(endpoint).hostname
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "::"):
        return ("If Ollama is not installed, download it from https://ollama.com/download. "
                "If it is installed, open Ollama or run 'ollama serve', then retry.")
    return ("Check that the configured Ollama server is running and reachable. "
            "If it needs installation, see https://ollama.com/download; "
            "you do not need a separate local Ollama installation.")


def model_api(endpoint: str, operation: str, body: dict | None = None, *, timeout: int = 15) -> dict:
    base = endpoint.removesuffix("/api/chat")
    request = urllib.request.Request(
        f"{base}/api/{operation}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.load(response)
        if not isinstance(result, dict) or result.get("error"):
            raise ValueError(str(result))
        return result
    except urllib.error.HTTPError as error:
        error.close()
        raise OllamaRequestError(f"Ollama /api/{operation} returned HTTP {error.code} at {base}. "
                                 f"{ollama_connection_help(endpoint)}") from error
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise OllamaRequestError(f"Ollama /api/{operation} failed at {base}: {error}. "
                                 f"{ollama_connection_help(endpoint)}") from error


def model_catalog(endpoint: str) -> list[dict]:
    """Require a real catalog; missing or malformed data never means empty."""
    entries = model_api(endpoint, "tags").get("models")
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict) or not (entry.get("name") or entry.get("model"))
        for entry in entries
    ):
        raise OllamaRequestError("Ollama returned an invalid model catalog; no default was downloaded.")
    return entries


def bootstrap_empty_catalog(endpoint: str, entries: list[dict]) -> list[dict]:
    """Install one recommended model only on an explicitly empty server."""
    if entries:
        return entries
    # Recheck before mutating the service in case another client added a model.
    entries = model_catalog(endpoint)
    if entries:
        return entries
    print(f"No Ollama models installed. Downloading recommended default {DEFAULT_REVIEW_MODEL} "
          "(this may require substantial disk space).", flush=True)
    result = model_api(endpoint, "pull", {"model": DEFAULT_REVIEW_MODEL, "stream": False}, timeout=3600)
    if result.get("status") != "success":
        raise OllamaRequestError(f"Default model download did not complete: {result}. "
                                 f"Retry or install a compatible model of your choice.")
    entries = model_catalog(endpoint)
    if not any((entry.get("name") or entry.get("model")) == DEFAULT_REVIEW_MODEL for entry in entries):
        raise OllamaRequestError(f"Ollama did not report {DEFAULT_REVIEW_MODEL} after downloading it.")
    return entries


def installed_vision_models(endpoint: str, entries: list[dict] | None = None) -> list[str]:
    """Discover local vision-capable models, without downloading or loading them."""
    if entries is None:
        entries = model_catalog(endpoint)
    candidates = []
    for entry in entries:
        name = entry.get("name") or entry.get("model")
        if not name or entry.get("remote_host") or name.endswith("-cloud") or name.endswith(":cloud"):
            continue
        details = model_api(endpoint, "show", {"model": name})
        if details.get("remote_host") or "vision" not in details.get("capabilities", []):
            continue
        candidates.append((entry.get("size") or 0, name))
    # Disk size is a deterministic, rough resource proxy, not a quality rating.
    return [name for _, name in sorted(candidates)]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="OCR PDF whose scan is authoritative")
    parser.add_argument("tagging_report", type=Path, help="initial block report JSON")
    parser.add_argument("output", type=Path, help="append-safe review JSONL")
    parser.add_argument("--review-model", help="Standard or single reviewer model")
    routing = parser.add_mutually_exclusive_group()
    routing.add_argument("--adaptive-review", dest="adaptive_review", action="store_true", help="Route difficult pages to a second installed reviewer when available")
    routing.add_argument("--no-adaptive-review", dest="adaptive_review", action="store_false", help="Use a single reviewer for every page")
    parser.set_defaults(adaptive_review=None)
    parser.add_argument("--advanced-review-model", help="Advanced reviewer (enables adaptive routing)")
    parser.add_argument("--review-similarity", type=float, default=0.97, help="Minimum OCR agreement for standard review")
    parser.add_argument("--extract-model", default=PADDLEOCR_MODEL, help="Extractor model (defaults to PaddleOCR-VL)")
    parser.add_argument("--primary-extraction", action="store_true", help="Review the existing AI-extracted text layer without re-running extraction")
    parser.add_argument("--skip-extractor", action="store_true")
    parser.add_argument("--pages", help="page selection such as 1-10,14,20")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--endpoint", help="Ollama chat URL (defaults to OLLAMA_HOST)")
    parser.add_argument("--dpi", type=int, default=180)
    args = parser.parse_args()
    if not 0 < args.review_similarity <= 1:
        parser.error('--review-similarity must be greater than 0 and at most 1')
    try:
        args.endpoint = args.endpoint or ollama_endpoint()
        endpoint_parts = urlsplit(args.endpoint)
        if endpoint_parts.scheme not in ("http", "https") or not endpoint_parts.hostname:
            raise ValueError("Expected an HTTP(S) Ollama endpoint")
        if args.adaptive_review is False and args.advanced_review_model:
            parser.error("--advanced-review-model requires adaptive review")
        if args.review_model and args.review_model == args.advanced_review_model:
            parser.error("Adaptive reviewers must have different model names")

        # Explicit selections work even with older servers lacking capability metadata.
        # An explicitly selected standard model is single-reviewer unless adaptive
        # mode or a second model is explicitly requested.
        discover = not args.review_model or (
            args.adaptive_review is True and not args.advanced_review_model
        )
        entries = model_catalog(args.endpoint)
        if discover and not args.review_model and not args.advanced_review_model and (
            args.skip_extractor or not args.extract_model or args.extract_model == PADDLEOCR_MODEL
        ):
            entries = bootstrap_empty_catalog(args.endpoint, entries)
        models = installed_vision_models(args.endpoint, entries) if discover else []
        if not args.review_model:
            available = [name for name in models if name != args.advanced_review_model]
            if not available:
                parser.error("No suitable installed vision reviewer found; existing models are left untouched. "
                             "Install a compatible model or specify --review-model "
                             "(and optionally --no-adaptive-review).")
            args.review_model = available[0]
            if args.adaptive_review is not False and not args.advanced_review_model:
                args.advanced_review_model = available[-1] if len(available) > 1 else None
        elif args.adaptive_review is True and not args.advanced_review_model:
            alternatives = [name for name in models if name != args.review_model]
            args.advanced_review_model = alternatives[-1] if alternatives else None

        args.adaptive_review = bool(args.advanced_review_model)
        args.extract_model = args.extract_model or PADDLEOCR_MODEL
    except (OllamaRequestError, ValueError) as error:
        parser.error(str(error))
    return args


def selected_pages(specification: str | None, maximum: int) -> list[int]:
    if not specification:
        return list(range(1, maximum + 1))
    pages: set[int] = set()
    for part in specification.split(","):
        if "-" in part:
            start, end = (int(value) for value in part.split("-", 1))
            pages.update(range(start, end + 1))
        else:
            pages.add(int(part))
    invalid = sorted(page for page in pages if not 1 <= page <= maximum)
    if invalid:
        raise ValueError(f"page selection outside 1-{maximum}: {invalid}")
    return sorted(pages)


def wait_if_paused() -> None:
    """Pause at work boundaries while the viewer renews its job-local lease."""
    value = os.environ.get("PDF_MAGIC_PAUSE_LEASE")
    if not value:
        return
    lease = Path(value)

    def active() -> bool:
        try:
            # A disconnected or killed native host cannot strand this job.
            return time.time() - lease.stat().st_mtime < 5
        except FileNotFoundError:
            return False

    if not active():
        return
    print("PDF_MAGIC_CONTROL paused", flush=True)
    while active():
        time.sleep(0.25)
    print("PDF_MAGIC_CONTROL resumed", flush=True)


def review_cooldown(elapsed: float) -> float:
    """Allow other GPU work between requests without changing model settings."""
    profile = os.environ.get("PDF_MAGIC_PERFORMANCE", "background")
    if profile == "background":
        return min(30.0, max(1.0, elapsed * 0.5))
    if profile == "balanced":
        return min(5.0, max(0.25, elapsed * 0.1))
    return 0.0


def ollama_chat(
    endpoint: str,
    model: str,
    prompt: str,
    image: bytes,
    schema: dict[str, object] | str,
    *,
    can_split: bool = False,
    include_review_prompt: bool = True,
) -> str:
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": prompt,
                "images": [base64.b64encode(image).decode("ascii")],
            }
        ],
        "stream": False,
    }
    if schema:
        # The primary layout extractor has its own structured OCR prompt.
        if include_review_prompt:
            payload["messages"].insert(0, {
                "role": "system",
                "content": Path(__file__).with_name("review-prompt.txt").read_text(encoding="utf-8"),
            })
        payload["format"] = schema
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    for attempt in range(len(OLLAMA_RETRY_DELAYS) + 1):
        wait_if_paused()
        try:
            started = time.monotonic()
            with urllib.request.urlopen(request, timeout=1800) as response:
                result = json.load(response)
            cooldown = review_cooldown(time.monotonic() - started)
            if cooldown:
                time.sleep(cooldown)
            return result["message"]["content"]
        except urllib.error.HTTPError as error:
            error.close()
            internal_error = error.code == 500
            retry_limit = 1 if internal_error and can_split else len(OLLAMA_RETRY_DELAYS)
            if error.code not in (500, 502, 503, 504) or attempt >= retry_limit:
                error_type = OllamaInternalServerError if internal_error else OllamaRequestError
                raise error_type(
                    f"Ollama returned HTTP {error.code} for {model}: {error.reason}"
                ) from error
            failure = error
        except (ConnectionError, TimeoutError, http.client.IncompleteRead) as error:
            failure = error
        except urllib.error.URLError as error:
            if not isinstance(error.reason, (ConnectionError, TimeoutError)):
                raise OllamaRequestError(f"Ollama request failed for {model}: {error.reason}") from error
            failure = error.reason

        if attempt == len(OLLAMA_RETRY_DELAYS):
            raise OllamaRequestError(f"Ollama lost the connection while running {model}: {failure}")
        delay = OLLAMA_RETRY_DELAYS[attempt]
        print(f"PDF_MAGIC_OLLAMA_RETRY {model}. Retrying in {delay}s…", flush=True)
        time.sleep(delay)


class PageRenderError(RuntimeError):
    """Neither renderer could produce a fresh image for this review page."""


def read_rendered_png(output: Path) -> bytes:
    from PIL import Image

    with Image.open(output) as image:
        if image.format != "PNG":
            raise ValueError("renderer did not produce a PNG")
        image.verify()
    return output.read_bytes()


def render_with_pdfium(pdf: Path, page: int, output: Path, dpi: int) -> None:
    try:
        import pypdfium2 as pdfium
    except ImportError as error:
        raise RuntimeError("PDFium is unavailable; run setup/python.sh or install pypdfium2 "
                           "in the review Python environment") from error

    with pdfium.PdfDocument(pdf) as document:
        with closing(document[page - 1]) as pdf_page:
            with closing(pdf_page.render(scale=dpi / 72, grayscale=True)) as bitmap:
                with bitmap.to_pil() as image:
                    image.save(output, format="PNG")


def render_page(pdf: Path, page: int, output: Path, dpi: int) -> bytes:
    # The same temporary filename is reused for every page. Never accept a
    # previous page or partial image after a renderer crashes.
    output.unlink(missing_ok=True)
    try:
        subprocess.run(
            [
                "gs",
                "-q",
                "-dSAFER",
                "-dBATCH",
                "-dNOPAUSE",
                "-sDEVICE=pnggray",
                f"-r{dpi}",
                f"-dFirstPage={page}",
                f"-dLastPage={page}",
                f"-sOutputFile={output}",
                str(pdf),
            ],
            check=True,
        )
        return read_rendered_png(output)
    except (OSError, subprocess.SubprocessError, ValueError, SyntaxError) as ghostscript_error:
        output.unlink(missing_ok=True)
        print(f"Page {page}: Ghostscript rendering failed ({ghostscript_error}); trying PDFium.",
              flush=True)
        try:
            render_with_pdfium(pdf, page, output, dpi)
            return read_rendered_png(output)
        except Exception as pdfium_error:
            output.unlink(missing_ok=True)
            raise PageRenderError(
                f"Ghostscript rendering failed: {ghostscript_error}; "
                f"PDFium rendering failed: {pdfium_error}"
            ) from pdfium_error

@cache
def paddleocr_pipeline():
    try:
        from paddleocr import PaddleOCRVL
    except ImportError:
        raise SystemExit("Run ./setup/paddleocr.sh and use .venv-paddleocr/bin/python for PaddleOCR-VL.") from None
    return PaddleOCRVL(pipeline_version="v1.8", device="cpu",
                       use_doc_orientation_classify=False, use_doc_unwarping=False)


def extract_visual_text(args: argparse.Namespace, image: bytes, image_path: Path) -> str:
    if args.skip_extractor:
        return ""
    if args.extract_model == PADDLEOCR_MODEL:
        started = time.monotonic()
        results = paddleocr_pipeline().predict(str(image_path))
        text = "\n\n".join(result.markdown["markdown_texts"] for result in results).strip()
        cooldown = review_cooldown(time.monotonic() - started)
        if cooldown:
            time.sleep(cooldown)
        return text
    prompt = (
        "Transcribe this historical scanned page exactly. Preserve names, initials, "
        "punctuation, numbers, currency, percentages, table rows, and reading order. "
        "Preserve visibly printed misspellings, typographical errors, and grammatical "
        "errors verbatim, even when the intended word is obvious. Do not spellcheck, "
        "silently correct source typos, or add [sic]. Do not modernize spelling and "
        "do not infer obscured characters. Mark an "
        "unreadable character with [?]. Return plain text only."
    )
    result = ollama_chat(args.endpoint, args.extract_model, prompt, image, "")
    return re.sub(r"<\|[^>]+\|>", "", result).strip()


def decision_schema(block_ids: list[str]) -> dict[str, object]:
    return {
        "type": "object",
        "properties": {
            "decisions": {
                "type": "array",
                "minItems": len(block_ids),
                "maxItems": len(block_ids),
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": block_ids},
                        "type": {
                            "type": "string",
                            "enum": [
                                "body",
                                "heading1",
                                "heading2",
                                "heading3",
                                "heading4",
                                "heading5",
                                "heading6",
                                "table",
                                "artifact",
                                "noise",
                            ],
                        },
                        "text": {"type": "string"},
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                        "sensitive_change_evidence": {"type": "string"},
                        "notes": {"type": "string"},
                        "tilde_corrections": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "offset": {"type": "integer", "minimum": 0},
                                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                                    "visual_evidence": {"type": "string"},
                                },
                                "required": ["offset", "confidence", "visual_evidence"],
                            },
                        },
                    },
                    "required": [
                        "id",
                        "type",
                        "text",
                        "confidence",
                        "sensitive_change_evidence",
                        "notes",
                        "tilde_corrections",
                    ],
                },
            }
        },
        "required": ["decisions"],
    }


def review_blocks(
    args: argparse.Namespace,
    image: bytes,
    page: int,
    blocks: list[dict[str, object]],
    visual_text: str,
    *,
    can_split: bool = False,
    verify_protected_changes: bool = False,
) -> list[dict[str, object]] | None:
    compact_blocks = [
        {
            "id": block["id"],
            "initial_type": block["type"],
            "text": block["text"],
            "protected_tokens": block["protected_tokens"],
            "position": block["position"],
            "tilde_candidates": tilde_candidates(str(block["text"])),
        }
        for block in blocks
    ]
    prompt = f"""You are reviewing page {page} of the supplied document.

Return exactly one decision for every supplied block ID, in the same order.
Classify each block as body, heading1 through heading6, table, artifact, or noise.

Rules:
- The page image is authoritative. Existing OCR and the specialist transcript are clues.
- Body prose must become one logical line per paragraph. Join wrapped lines and remove a
  line-end hyphen only when the image clearly shows a split word.
- A table title or all-caps cell is not automatically a section heading. Classify table
  captions, headers, rows, numeric columns, and dot leaders as table.
- Inspect every tilde_candidates entry against the image: word-internal '~' can be
  a misrecognized hyphen (for example self~regulatory). Replace it with '-' only
  when the image clearly shows a hyphen, with block confidence at least 0.98.
  For each replacement, add a tilde_corrections entry with the supplied original
  Unicode character offset, confidence at least 0.98, and visual_evidence describing
  the visible mark. Do not use linguistic plausibility as visual evidence.
  Preserve legitimate tildes in mathematics, code, URLs, and prose. If blurry or
  ambiguous, keep '~' and explain in notes. Return [] when no tildes are corrected.
- Names, corporate names, personal initials, dates, section numbers, page references,
  quantities, dollar amounts, percentages, and table values are protected evidence.
  Never normalize or guess them. If any protected token changes, confidence must be at
  least 0.98 and sensitive_change_evidence must briefly state what is visibly legible.
- Use heading1 only for document parts, chapters, and appendices. Use heading2 for
  primary sections, heading3 for lettered subsections, heading4 for numbered
  subsections, heading5 for lowercase clauses, and heading6 for parenthesized Roman
  subclauses. Assign a deep level only when the hierarchy is consistent in the
  document. Printed running headers, page numbers, and Google footers are artifacts.
- Classify a block as noise only when its entire area has no legible printed text.
  Blank areas, scan speckles, and bleed-through can produce false OCR. Use confidence
  of at least 0.98 only when the image clearly supports removing the entire block.
  Describe the visible evidence in notes and return an empty text string for noise.
- If uncertain, retain the supplied text and explain the uncertainty in notes.

Specialist visual transcript (may also contain errors):
{visual_text}

Blocks:
{json.dumps(compact_blocks, ensure_ascii=False, separators=(',', ':'))}
"""
    if verify_protected_changes:
        prompt += """
This is a focused second visual check for a proposed change to protected text.
Re-inspect each supplied block's position in the page image. If a protected
token is absent, describe the printed text or blank space actually visible
there in sensitive_change_evidence. Do not merely assert that OCR is wrong.
If the image does not confirm the change, retain the provided source text.
"""
    expected = [str(block["id"]) for block in blocks]
    raw = ollama_chat(args.endpoint, args.review_model, prompt, image, decision_schema(expected), can_split=can_split)
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, re.IGNORECASE | re.DOTALL)
    try:
        candidate = json.loads(fence[1] if fence else raw)
    except json.JSONDecodeError:
        return None
    decisions = candidate.get("decisions") if isinstance(candidate, dict) else None
    if not isinstance(decisions, list) or len(decisions) != len(expected):
        return None
    by_id = {}
    for decision in decisions:
        block_id = decision.get("id") if isinstance(decision, dict) else None
        if not isinstance(block_id, str) or block_id not in expected or block_id in by_id:
            return None
        confidence = decision.get("confidence")
        if (
            not isinstance(decision.get("type"), str)
            or not isinstance(decision.get("text"), str)
            or type(confidence) not in (int, float)
            or not 0 <= confidence <= 1
        ):
            return None
        by_id[block_id] = decision
    return [by_id[block_id] for block_id in expected]


def review_page(
    args: argparse.Namespace,
    image: bytes,
    page: int,
    blocks: list[dict[str, object]],
    visual_text: str,
) -> dict[str, object]:
    decisions = []
    unreviewed = []

    def review_batch(batch: list[dict[str, object]], remaining_splits: int) -> None:
        can_split = remaining_splits > 0 and len(batch) > 1
        try:
            reviewed = review_blocks(args, image, page, batch, visual_text, can_split=can_split)
        except OllamaInternalServerError:
            if not can_split:
                raise
            print(f"Page {page}: retrying {len(batch)} blocks in smaller groups after Ollama HTTP 500.", flush=True)
            reviewed = None
        if reviewed is None and len(blocks) == 1:
            reviewed = review_blocks(args, image, page, batch, visual_text)
        if reviewed is not None:
            decisions.extend(reviewed)
        elif can_split:
            middle = len(batch) // 2
            review_batch(batch[:middle], remaining_splits - 1)
            review_batch(batch[middle:], remaining_splits - 1)
        else:
            unreviewed.extend(block["id"] for block in batch)

    review_batch(blocks, remaining_splits=2)
    if unreviewed:
        print(f"Page {page}: retained existing OCR for {len(unreviewed)} blocks without a valid model review.", flush=True)
    return {
        "page": page,
        "extract_model": None if args.skip_extractor else args.extract_model,
        "review_model": args.review_model,
        "decisions": decisions,
        "unreviewed_block_ids": unreviewed,
    }


def normalized_text(text: str) -> str:
    return " ".join(text.split())


def difficulty_reasons(blocks: list[dict[str, object]], visual_text: str, threshold: float) -> list[str]:
    """Cheap, conservative proxies for pages requiring more visual reasoning."""
    reasons = []
    initial = normalized_text(" ".join(str(block["text"]) for block in blocks))
    visual = normalized_text(visual_text)
    if not initial or not visual:
        reasons.append("missing-transcript")
    elif SequenceMatcher(None, initial, visual, autojunk=False).ratio() < threshold:
        reasons.append("ocr-disagreement")
    if any(block.get("type") == "table" for block in blocks):
        reasons.append("table-layout")
    if any(mark in initial or mark in visual for mark in ("[?]", "\ufffd")):
        reasons.append("unreadable-character")
    if any(tilde_candidates(str(block["text"])) for block in blocks):
        reasons.append("ambiguous-punctuation")
    if visual and any(
        normalized_text(str(token)) not in visual
        for block in blocks for token in block.get("protected_tokens", [])
        if str(token).strip()
    ):
        reasons.append("protected-token-disagreement")
    positions = [block.get("position", {}) for block in blocks if block.get("type") != "artifact"]
    for i, left in enumerate(positions):
        if not all(isinstance(left.get(k), (int, float)) for k in ("x", "top_y", "bottom_y")):
            continue
        for right in positions[i + 1:]:
            if not all(isinstance(right.get(k), (int, float)) for k in ("x", "top_y", "bottom_y")):
                continue
            overlap = min(left["top_y"], right["top_y"]) - max(left["bottom_y"], right["bottom_y"])
            if overlap > 0 and abs(left["x"] - right["x"]) >= 72:
                reasons.append("possible-multiple-columns")
                return reasons
    return reasons


def escalation_reasons(record: dict[str, object], blocks: list[dict[str, object]]) -> list[str]:
    """Never trust a fast review's confidence alone for consequential changes."""
    decisions = record["decisions"]
    by_id = {block["id"]: block for block in blocks}
    reasons = []
    if record["unreviewed_block_ids"] or len(decisions) != len(blocks):
        reasons.append("incomplete-review")
    if any(
        decision["type"] not in ("body", "heading1", "heading2", "heading3", "heading4",
                                 "heading5", "heading6", "table", "artifact", "noise")
        or not isinstance(decision.get("notes"), str)
        or not isinstance(decision.get("sensitive_change_evidence"), str)
        or not isinstance(decision.get("tilde_corrections"), list)
        for decision in decisions
    ):
        reasons.append("invalid-review")
    if any(decision["confidence"] < 0.95 for decision in decisions):
        reasons.append("low-review-confidence")
    if any(decision["type"] in ("noise", "artifact") and
           decision["type"] != by_id[decision["id"]]["type"] for decision in decisions):
        reasons.append("proposed-text-removal")
    if any(
        normalized_text(str(token)) not in normalized_text(decision["text"])
        for decision in decisions
        for token in by_id[decision["id"]].get("protected_tokens", [])
        if str(token).strip()
    ):
        reasons.append("proposed-protected-change")
    if any(decision.get("tilde_corrections") for decision in decisions):
        reasons.append("proposed-punctuation-change")
    return reasons


def preserve_review_spellings(record: dict[str, object], blocks: list[dict[str, object]]) -> dict[str, object]:
    """Guard final decisions by block ID after adaptive routing has evaluated raw proposals."""
    by_id = {block["id"]: block for block in blocks}
    for decision in record["decisions"]:
        block = by_id[decision["id"]]
        # Never accept recognizer scores supplied by a model response.
        decision.pop("word_ocr", None)
        decision.pop("preserved_spellings", None)
        if "word_ocr" in block:
            decision["word_ocr"] = block["word_ocr"]
        proposed = decision.get("text")
        if isinstance(proposed, str):
            text, preserved = preserve_source_spellings(
                str(block["text"]), proposed, block.get("word_ocr"), decision.get("confidence")
            )
            decision["text"] = text
            if preserved:
                decision["preserved_spellings"] = preserved
                decision["notes"] = str(decision.get("notes", "")) + (
                    " Source spelling guard retained: "
                    + ", ".join(item["source"] for item in preserved)
                    + ". Model correction claims do not override these spellings."
                )
    return record


def confirm_protected_changes(args: argparse.Namespace, image: bytes, page: int,
                              blocks: list[dict[str, object]], visual_text: str,
                              record: dict[str, object]) -> dict[str, object]:
    """Retry missing evidence once, without bypassing the export guard."""
    def has_evidence(decision: dict[str, object]) -> bool:
        value = decision.get("sensitive_change_evidence")
        return isinstance(value, str) and bool(value.strip())

    by_id = {block["id"]: block for block in blocks}
    targets = {
        decision["id"]: decision for decision in record["decisions"]
        if decision.get("type") != "noise"
        and decision.get("confidence", 0) >= 0.98
        and decision["text"].strip()
        and not has_evidence(decision)
        and any(token not in decision["text"]
                for token in by_id[decision["id"]].get("protected_tokens", []) if token)
    }
    if not targets:
        return record
    pending = [block for block in blocks if block["id"] in targets]
    try:
        candidates = review_blocks(args, image, page, pending, visual_text,
                                   verify_protected_changes=True)
    except OllamaRequestError:
        candidates = None
    confirmed = {
        decision["id"]: decision for decision in candidates or []
        if decision["id"] in targets
        and decision["confidence"] >= 0.98
        and has_evidence(decision)
        and decision["type"] == targets[decision["id"]]["type"]
        and normalized_text(decision["text"]) == normalized_text(targets[decision["id"]]["text"])
    }
    record["decisions"] = [confirmed.get(decision["id"], decision) for decision in record["decisions"]]
    record["protected_evidence_retry"] = {
        "confirmed": list(confirmed),
        "unresolved": [block["id"] for block in pending if block["id"] not in confirmed],
    }
    return record


def route_review(args: argparse.Namespace, image: bytes, page: int,
                 blocks: list[dict[str, object]], visual_text: str) -> dict[str, object]:
    """Run one reviewer, or escalate once and discard the provisional review."""
    advanced = getattr(args, "advanced_review_model", None)
    if not advanced:
        record = review_page(args, image, page, blocks, visual_text)
        return preserve_review_spellings(
            confirm_protected_changes(args, image, page, blocks, visual_text, record), blocks
        )
    reasons = difficulty_reasons(blocks, visual_text, args.review_similarity)
    if getattr(args, "primary_extraction", False):
        reasons = [reason for reason in reasons if reason not in ("missing-transcript", "ocr-disagreement", "protected-token-disagreement")]
    attempted = []
    if not reasons:
        attempted.append(args.review_model)
        try:
            record = review_page(args, image, page, blocks, visual_text)
        except OllamaInternalServerError:
            reasons = ["standard-review-failed"]
        else:
            reasons = escalation_reasons(record, blocks)
            if not reasons:
                record.update(review_route="standard", review_reasons=[], review_attempts=attempted)
                return preserve_review_spellings(record, blocks)
    attempted.append(advanced)
    print(f"Page {page}: advanced review ({', '.join(reasons)}).", flush=True)
    advanced_args = argparse.Namespace(**{**vars(args), "review_model": advanced})
    record = review_page(advanced_args, image, page, blocks, visual_text)
    record.update(review_route="advanced", review_reasons=reasons, review_attempts=attempted)
    return preserve_review_spellings(
        confirm_protected_changes(advanced_args, image, page, blocks, visual_text, record), blocks
    )


def completed_pages(path: Path) -> set[int]:
    if not path.exists():
        return set()
    pages = set()
    offset = 0
    with path.open("r+b") as checkpoint:
        for line in checkpoint:
            if not line.endswith(b"\n"):
                checkpoint.truncate(offset)
                break
            if line.strip():
                pages.add(int(json.loads(line)["page"]))
            offset += len(line)
    return pages


def ollama_setup_command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Check the configured Ollama server.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-ollama", action="store_true")
    mode.add_argument("--setup-ollama", action="store_true")
    parser.add_argument("--endpoint", help="Ollama chat URL (defaults to OLLAMA_HOST)")
    args = parser.parse_args(argv)
    try:
        endpoint = args.endpoint or ollama_endpoint()
        entries = model_catalog(endpoint)
        if args.setup_ollama:
            entries = bootstrap_empty_catalog(endpoint, entries)
            print("Installed Ollama models:")
            for entry in entries:
                print(entry.get("name") or entry.get("model"))
            if not installed_vision_models(endpoint, entries):
                print("No installed model reports vision support. Choose or install a compatible model; "
                      "existing models were not changed.", file=sys.stderr)
                return 1
    except (OllamaRequestError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in ("--check-ollama", "--setup-ollama"):
        return ollama_setup_command(sys.argv[1:])
    args = parse_args()
    if not args.pdf.is_file() or not args.tagging_report.is_file():
        raise SystemExit("PDF or tagging report not found")
    if args.output.exists() and not args.resume:
        raise SystemExit(f"Refusing to overwrite existing review: {args.output}")

    report = json.loads(args.tagging_report.read_text())
    by_page: dict[int, list[dict[str, object]]] = defaultdict(list)
    for block in report["blocks"]:
        by_page[int(block["page"])].append(block)
    maximum_page = max(by_page, default=int(report["pages"]))
    pages = selected_pages(args.pages, maximum_page)
    done = completed_pages(args.output) if args.resume else set()
    if done:
        print(f"Reviewed page {max(done)}/{report['pages']}", flush=True)

    with tempfile.TemporaryDirectory(prefix="ollama-ocr-review-") as temporary:
        image_path = Path(temporary) / "page.png"
        with args.output.open("a", encoding="utf-8") as output:
            if os.environ.get("PDF_MAGIC_PAUSE_LEASE"):
                print("PDF_MAGIC_CONTROL ready", flush=True)
            for page in pages:
                if page in done or not by_page.get(page):
                    continue
                wait_if_paused()
                try:
                    image = render_page(args.pdf, page, image_path, args.dpi)
                    # A primary AI text layer is already the extractor transcript.
                    # Do not run the extractor again or treat this as independent agreement.
                    visual_text = "" if args.primary_extraction else extract_visual_text(args, image, image_path)
                    observed, word_status = raster_words(image_path)
                    attach_word_evidence(by_page[page], observed, visual_text)
                    record = route_review(args, image, page, by_page[page], visual_text)
                    record["word_ocr_engine"] = "tesseract-tsv"
                    record["word_ocr_status"] = word_status
                    if word_status != "ok":
                        print(f"Page {page}: word confidence {word_status}; retaining uncertain spellings.", flush=True)
                except (OllamaRequestError, PageRenderError) as error:
                    raise SystemExit(f"Page {page}: {error}. Completed page reviews were saved.") from None
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
                output.flush()
                os.fsync(output.fileno())
                print(f"Reviewed page {page}/{report['pages']}")
            if os.environ.get("PDF_MAGIC_PAUSE_LEASE"):
                print("PDF_MAGIC_CONTROL done", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
