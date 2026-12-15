"""Word confidence evidence and comparisons, without model downloads."""
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ocr.word_confidence import attach_word_evidence, parse_tsv, raster_words
from ocr.spelling import preserve_source_spellings
from ocr.compare import compare
from ocr.dates import normalize_ocr_dates
from ocr.punctuation import tilde_change_warning


def evidence(source, observed, specialist):
    blocks = [{"text": source}]
    attach_word_evidence(blocks, [(word, 0.97) for word in observed.split()], specialist)
    return blocks[0]["word_ocr"]


def test_measured_scores_not_model_guesses():
    tsv = ("level\tconf\ttext\n1\t-1\t\n5\t97.5\tmember\n"
           "5\t-1\tunknown\n5\t88\tself-regulatory\n5\tnan\tbroken\n")
    assert parse_tsv(tsv) == [("member", 0.975), ("unknown", None),
                              ("self", None), ("regulatory", None), ("broken", None)]
    with patch("ocr.word_confidence.subprocess.run", side_effect=FileNotFoundError):
        assert raster_words("page.png") == ([], "unavailable: FileNotFoundError")


def test_corroborated_recognition_error_can_be_repaired():
    source, proposed = "The rednction applies", "The reduction applies"
    scores = evidence(source, proposed, proposed)
    assert preserve_source_spellings(source, proposed, scores, 0.99) == (proposed, [])
    assert preserve_source_spellings(source, proposed, scores, 0.97)[0] == source
    scores[1]["confidence"] = 0.94
    assert preserve_source_spellings(source, proposed, scores, 1)[0] == source


def test_branch_typo_fixtures_preserved_despite_model_confidence():
    for typo, corrected in (("btgin", "begin"), ("mdember", "member"),
                            ("adition", "addition"), ("fullfill", "fulfill"), ("hugh", "huge")):
        source, proposed = f"They {typo} operations", f"They {corrected} operations"
        for raster, specialist in ((source, source), (source, proposed), (proposed, source)):
            assert preserve_source_spellings(source, proposed, evidence(source, raster, specialist), 1)[0] == source


def test_repeated_context_and_missing_specialist_fail_closed():
    source = "the rednction applies the rednction applies"
    proposed = source.replace("rednction", "reduction")
    assert preserve_source_spellings(source, proposed, evidence(source, proposed, proposed), 1)[0] == source
    source, proposed = "The rednction applies", "The reduction applies"
    assert preserve_source_spellings(source, proposed, evidence(source, proposed, ""), 1)[0] == source


def test_prior_pr_regressions_and_comparison():
    # PR #9, SEC STA petition, printed page 4; independently checked against the scan.
    old = "as a self~regulatory organization it"
    correct = "as a self-regulatory organization it"
    decision = {"confidence": 0.99, "tilde_corrections": [
        {"offset": old.index("~"), "confidence": 0.99, "visual_evidence": "Printed horizontal hyphen"}]}
    assert tilde_change_warning(old, correct, decision) is None
    assert tilde_change_warning(old, correct, {}) is not None
    # PR #10's recorded date fixture; not a newly inspected original scan.
    date = "Dec. I, 1994"
    assert normalize_ocr_dates(date)[0] == "Dec. 1, 1994"
    reference = correct + " They adition operations. The reduction applies."
    baseline = old + " They addition operations. The rednction applies."
    typo_source, typo_proposal = "They adition operations.", "They addition operations."
    typo_text, _ = preserve_source_spellings(
        typo_source, typo_proposal, evidence(typo_source, typo_source, typo_source), 1
    )
    error_source, error_proposal = "The rednction applies.", "The reduction applies."
    # Observed words use the same tokenizer as the TSV parser.
    from ocr.spelling import WORD
    blocks = [{"text": error_source}]
    attach_word_evidence(blocks, [(word, 0.97) for word in WORD.findall(error_proposal)], error_proposal)
    error_text, _ = preserve_source_spellings(error_source, error_proposal, blocks[0]["word_ocr"], 1)
    candidate = correct + " " + typo_text + " " + error_text
    result = compare(reference, baseline, candidate)
    assert result["baseline"]["word_errors"] == 3
    assert result["candidate"]["word_errors"] == 0
    assert result["word_errors_avoided"] == 3

def test_reordered_proposal_does_not_authorize_a_repair():
    source = "The rednction applies"
    proposed = "The reduction clearly applies"
    scores = evidence(source, "The reduction applies", "The reduction applies")
    assert preserve_source_spellings(source, proposed, scores, 1)[0] == "The rednction clearly applies"
