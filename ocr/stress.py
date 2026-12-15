"""Opt-in real-scan stress test: baseline OCR versus AI-reviewed OCR."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ocr.compare import compare


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def page_range(value):
    if not re.fullmatch(r"[1-9][0-9]*(?:-[1-9][0-9]*)?", value):
        raise argparse.ArgumentTypeError("Use one PDF page number or a contiguous range, e.g. 709-711.")
    first, _, last = value.partition("-")
    if last and int(last) < int(first):
        raise argparse.ArgumentTypeError("Page range must be ascending.")
    return value


def phrase_count(text, phrase):
    pattern = r"(?<!\w)" + re.escape(" ".join(phrase.split())) + r"(?!\w)"
    return len(re.findall(pattern, " ".join(text.split())))


def scored_words(decisions):
    words = [word for decision in decisions for word in decision.get("word_ocr", [])]
    scored = [word["confidence"] for word in words
              if type(word.get("confidence")) in (int, float) and 0 <= word["confidence"] <= 1]
    return words, scored


def tagged_pages(path, expected_pages):
    report = json.loads(path.read_text(encoding="utf-8"))
    if report["pages"] != expected_pages:
        raise ValueError(f"Expected {expected_pages} tagged pages, got {report['pages']}")
    pages = {page: [] for page in range(1, expected_pages + 1)}
    for block in report["blocks"]:
        if type(block["page"]) is not int or block["page"] not in pages:
            raise ValueError("Invalid page number in tagging report")
        if block["type"] != "artifact" and block["text"].strip():
            pages[block["page"]].append(block["text"])
    return {page: "\n\n".join(blocks) for page, blocks in pages.items()}


def review_stats(path, expected_text_pages=None, expected_pages=None):
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    decisions = [decision for record in records for decision in record["decisions"]]
    words, scored = scored_words(decisions)
    by_page = {}
    for record in records:
        page = record["page"]
        if (type(page) is not int or page < 1
                or (expected_pages is not None and page > expected_pages)):
            raise ValueError("Invalid review page number")
        if page in by_page:
            raise ValueError(f"Duplicate review record for page {page}")
        page_words, page_scores = scored_words(record["decisions"])
        by_page[page] = {
            "page": page,
            "reviewed_blocks": len(record["decisions"]),
            "unreviewed_blocks": len(record.get("unreviewed_block_ids", [])),
            "word_ocr_status": record.get("word_ocr_status"),
            "recorded_word_tokens": len(page_words),
            "scored_word_tokens": len(page_scores),
            "word_tokens_at_least_0_95": sum(score >= 0.95 for score in page_scores),
        }
    required = set(expected_text_pages or ())
    return {
        "pages_with_review_records": len(records),
        "missing_review_pages": sorted(required - by_page.keys()),
        "pages_without_decisions": sorted(page for page in required & by_page.keys()
                                          if not by_page[page]["reviewed_blocks"]),
        "pages_without_word_scores": sorted(page for page in required & by_page.keys()
                                            if not by_page[page]["scored_word_tokens"]
                                            or by_page[page]["word_ocr_status"] != "ok"),
        "per_page": [by_page[page] for page in sorted(by_page)],
        "reviewed_blocks": len(decisions),
        "unreviewed_blocks": sum(len(record.get("unreviewed_block_ids", [])) for record in records),
        "extract_models": sorted({str(record.get("extract_model")) for record in records}),
        "review_models": sorted({str(record.get("review_model")) for record in records}),
        "word_ocr_status": [record.get("word_ocr_status") for record in records],
        "recorded_word_tokens": len(words),
        "scored_word_tokens": len(scored),
        "word_tokens_at_least_0_95": sum(score >= 0.95 for score in scored),
        "retained_spelling_proposals": sum(len(decision.get("preserved_spellings", [])) for decision in decisions),
    }


def evaluate(baseline, candidate, reference, phrases, stats):
    errors = compare(reference, baseline, candidate) if reference is not None else None
    checks = [{"phrase": phrase, "baseline_count": phrase_count(baseline, phrase),
               "candidate_count": phrase_count(candidate, phrase),
               "required_count": max(1, phrase_count(reference, phrase)) if reference is not None else 1}
              for phrase in phrases]
    failures = []
    if errors and errors["candidate"]["word_errors"] > errors["baseline"]["word_errors"]:
        failures.append("AI-reviewed OCR increased reference word errors")
    for check in checks:
        if check["candidate_count"] < check["required_count"]:
            failures.append("Missing printed phrase: " + check["phrase"])
    if not stats["reviewed_blocks"]:
        failures.append("No actual AI review decisions")
    if stats["unreviewed_blocks"]:
        failures.append("Some OCR blocks were not reviewed")
    if not stats["scored_word_tokens"]:
        failures.append("No independent raster word scores recorded")
    for key, message in (
        ("missing_review_pages", "Missing review records on pages"),
        ("pages_without_decisions", "No review decisions on pages"),
        ("pages_without_word_scores", "Missing independent raster scores on pages"),
    ):
        if stats.get(key):
            failures.append(f"{message}: {stats[key]}")
    return {"word_error_comparison": errors, "phrase_checks": checks,
            "review": stats, "failures": failures, "passed": not failures}


def run_command(command, log, environment, timeout):
    start = time.monotonic()
    with log.open("w", encoding="utf-8") as stream:
        subprocess.run(command, cwd=ROOT, env=environment, stdout=stream,
                       stderr=subprocess.STDOUT, check=True, timeout=timeout)
    return round(time.monotonic() - start, 3)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--pages", required=True, type=page_range, help="PDF page indices, not printed labels")
    parser.add_argument("--output-dir", required=True, type=Path, help="New directory; retained even on failure")
    parser.add_argument("--reference", type=Path, help="Manually transcribed text of exactly the selected pages")
    parser.add_argument("--require-phrase", action="append", default=[], help="Exact printed phrase; repeat as needed")
    parser.add_argument("--extract-model")
    parser.add_argument("--review-model")
    parser.add_argument("--advanced-review-model")
    parser.add_argument("--no-adaptive-review", action="store_true")
    parser.add_argument("--timeout", type=int, default=14400, help="Maximum seconds per subprocess")
    args = parser.parse_args(argv)
    if not args.reference and not args.require_phrase:
        parser.error("Supply a manual reference or at least one printed phrase.")
    if any(not phrase.strip() for phrase in args.require_phrase) or args.timeout <= 0:
        parser.error("Phrases must be nonempty and timeout must be positive.")
    source = args.pdf.resolve(strict=True)
    reference = args.reference.read_text(encoding="utf-8") if args.reference else None
    if reference is not None and not reference.strip():
        parser.error("Reference transcription is empty.")
    if reference is not None and any(not phrase_count(reference, phrase) for phrase in args.require_phrase):
        parser.error("Each required phrase must appear in the manual reference.")
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    environment = os.environ.copy()
    # Never reuse a viewer checkpoint or pause lease across benchmark runs.
    for key in ("PDF_MAGIC_REVIEW_CHECKPOINT", "PDF_MAGIC_PAUSE_LEASE"):
        environment.pop(key, None)
    original_hash = digest(source)
    first, _, last = args.pages.partition("-")
    first, last = int(first), int(last or first)
    expected_pages = last - first + 1
    report = {"source_sha256": original_hash, "pdf_pages": args.pages,
              "reference_sha256": hashlib.sha256(reference.encode("utf-8")).hexdigest()
              if reference is not None else None,
              "performance_profile": environment.get("PDF_MAGIC_PERFORMANCE", "background")}
    subset = out / "sample.pdf"
    baseline = out / "baseline.pdf"
    candidate = out / "ai-reviewed.pdf"
    base_command = ["bash", str(ROOT / "ocr" / "scan.sh"), str(subset)]
    options = []
    for name in ("extract_model", "review_model", "advanced_review_model"):
        value = getattr(args, name)
        if value:
            options.extend(["--" + name.replace("_", "-"), value])
    if args.no_adaptive_review:
        options.append("--no-adaptive-review")
    report["ai_options"] = options
    try:
        report["slice_seconds"] = run_command(
            ["qpdf", "--empty", "--pages", str(source), args.pages, "--", str(subset)],
            out / "slice.log", environment, args.timeout)
        report["baseline_seconds"] = run_command(
            base_command + [str(baseline), "--force-ocr"], out / "baseline.log", environment, args.timeout)
        report["ai_seconds"] = run_command(
            base_command + [str(candidate), "--force-ocr", "--ai-review"] + options,
            out / "ai-reviewed.log", environment, args.timeout)
        baseline_pages = tagged_pages(baseline.with_suffix(".tagging.json"), expected_pages)
        candidate_pages = tagged_pages(candidate.with_suffix(".tagging.json"), expected_pages)
        # Use the union: losing all candidate text cannot exempt a baseline
        # text-bearing page from review, and true blank pages need no scores.
        required = {page for page in baseline_pages
                    if baseline_pages[page].strip() or candidate_pages[page].strip()}
        stats = review_stats(candidate.with_suffix(".review.jsonl"), required, expected_pages)
        report["page_coverage"] = [
            {"subset_page": page, "source_pdf_page": first + page - 1,
             "baseline_words": len(baseline_pages[page].split()),
             "candidate_words": len(candidate_pages[page].split())}
            for page in baseline_pages
        ]
        report.update(evaluate(baseline.with_suffix(".txt").read_text(encoding="utf-8"),
                               candidate.with_suffix(".txt").read_text(encoding="utf-8"),
                               reference, args.require_phrase, stats))
        for page in sorted(required):
            if not candidate_pages[page].strip():
                report["failures"].append(f"Candidate lost all text on subset page {page}")
        report["passed"] = not report["failures"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        report.update(passed=False, failures=[str(error)])
    finally:
        report["source_unchanged"] = digest(source) == original_hash
        if not report["source_unchanged"]:
            report["passed"] = False
            report.setdefault("failures", []).append("Source PDF changed")
        (out / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
