"""Fast stress-harness tests; do not download models or run actual OCR in CI."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ocr import stress


def stats():
    return {"reviewed_blocks": 1, "unreviewed_blocks": 0, "scored_word_tokens": 1}


def test_phrase_and_reference_checks():
    reference = "the floundernig ARBC and through consideration"
    result = stress.evaluate("the floundernig ARBC and throuqh consideration",
                             reference, reference, ["floundernig", "through consideration"], stats())
    assert result["passed"]
    assert result["word_error_comparison"]["word_errors_avoided"] == 1
    worse = stress.evaluate(reference, reference.replace("floundernig", "floundering"),
                            reference, ["floundernig"], stats())
    assert not worse["passed"]
    assert len(worse["failures"]) == 2


def test_missing_review_and_scores_fail():
    result = stress.evaluate("typo", "typo", None, ["typo"],
                             {"reviewed_blocks": 0, "unreviewed_blocks": 1, "scored_word_tokens": 0})
    assert not result["passed"]
    assert len(result["failures"]) == 3


def test_page_range_and_word_boundaries():
    assert stress.page_range("709-711") == "709-711"
    for value in ("0", "9-2", "1,2", "-1"):
        with pytest.raises(Exception):
            stress.page_range(value)
    assert stress.phrase_count("through\n consideration, throughout consideration", "through consideration") == 1


def test_full_command_contract_and_report(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    source.write_bytes(b"source fixture")
    out = tmp_path / "run"
    calls = []

    def fake_run(command, log, environment, timeout):
        calls.append(command)
        assert "PDF_MAGIC_REVIEW_CHECKPOINT" not in environment
        if command[0] == "qpdf":
            Path(command[-1]).write_bytes(b"subset fixture")
        else:
            target = Path(command[3])
            target.write_bytes(b"output fixture")
            recognized = "floundernig" if "--ai-review" in command else "floundering"
            target.with_suffix(".txt").write_text(recognized)
            target.with_suffix(".tagging.json").write_text(json.dumps({
                "pages": 1, "blocks": [{"page": 1, "type": "body", "text": recognized}],
            }))
            if "--ai-review" in command:
                target.with_suffix(".review.jsonl").write_text(json.dumps({
                    "page": 1, "extract_model": "extract", "review_model": "review",
                    "word_ocr_status": "ok", "unreviewed_block_ids": [],
                    "decisions": [{"word_ocr": [{"confidence": 0.97}]}],
                }) + "\n")
        return 0.1

    monkeypatch.setenv("PDF_MAGIC_REVIEW_CHECKPOINT", "stale")
    monkeypatch.setattr(stress, "run_command", fake_run)
    assert stress.main([str(source), "--pages", "1", "--output-dir", str(out),
                        "--require-phrase", "floundernig", "--review-model", "custom"]) == 0
    report = json.loads((out / "results.json").read_text())
    assert report["source_unchanged"] and report["passed"]
    assert calls[1][-1] == "--force-ocr"
    assert calls[2][-3:] == ["--ai-review", "--review-model", "custom"]
    assert report["review"]["word_tokens_at_least_0_95"] == 1
    assert report["word_error_comparison"] is None


def test_page_coverage_cannot_be_hidden_by_aggregate_scores(tmp_path):
    report = tmp_path / "review.jsonl"
    report.write_text(json.dumps({
        "page": 1, "word_ocr_status": "ok", "decisions": [
            {"word_ocr": [{"confidence": 0.99}]}],
    }) + "\n" + json.dumps({
        "page": 3, "word_ocr_status": "unavailable", "decisions": [
            {"word_ocr": [{"confidence": 0.99}]}],
    }) + "\n")
    metrics = stress.review_stats(report, {1, 2, 3}, 4)
    assert metrics["missing_review_pages"] == [2]
    assert metrics["pages_without_word_scores"] == [3]
    assert metrics["scored_word_tokens"] == 2
    assert metrics["per_page"][0]["word_tokens_at_least_0_95"] == 1
    result = stress.evaluate("same text", "same text", "same text", [], metrics)
    assert not result["passed"]
    assert len(result["failures"]) == 2


@pytest.mark.parametrize("pages", [[1, 1], [0], [3], [True]])
def test_invalid_review_page_records(tmp_path, pages):
    report = tmp_path / "review.jsonl"
    report.write_text("\n".join(json.dumps({"page": page, "decisions": []})
                                 for page in pages))
    with pytest.raises(ValueError, match="review"):
        stress.review_stats(report, {1}, 2)


def test_tagged_pages_keep_blank_pages_and_ignore_artifacts(tmp_path):
    report = tmp_path / "tagging.json"
    report.write_text(json.dumps({"pages": 3, "blocks": [
        {"page": 1, "type": "body", "text": "first"},
        {"page": 3, "type": "artifact", "text": "ignored"},
        {"page": 3, "type": "body", "text": "last"},
    ]}))
    assert stress.tagged_pages(report, 3) == {1: "first", 2: "", 3: "last"}
    with pytest.raises(ValueError, match="Expected 4 tagged pages"):
        stress.tagged_pages(report, 4)
