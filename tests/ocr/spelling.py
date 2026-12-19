import importlib.util
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ocr.spelling import preserve_source_spellings

spec = importlib.util.spec_from_file_location("spelling_tagger", ROOT / "ocr" / "tag.py")
tagger = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tagger
spec.loader.exec_module(tagger)


class SourceSpellingTests(unittest.TestCase):
    def test_real_printed_typos_survive_claimed_high_confidence_corrections(self):
        for source, corrected in [("btgin", "begin"), ("mdember", "member"),
                                  ("adition", "addition"), ("fullfill", "fulfill"),
                                  ("hugh", "huge")]:
            with self.subTest(source=source):
                block = tagger.LogicalBlock(0, 1, f"They {source} operations.", "P", "body", [])
                accepted, warning = tagger.apply_review(block, "b1", {"b1": {
                    "type": "body", "text": f"They {corrected} operations.",
                    "confidence": 1.0, "sensitive_change_evidence": "Visibly legible.",
                }})
                self.assertTrue(accepted)
                self.assertIn(source, block.text)
                self.assertIn("source spellings preserved", warning)

    def test_spelling_preservation_keeps_layout_and_larger_recognition_repairs(self):
        source = "~ In adition, mdember banks have inter- rupted SRS operations."
        proposed = "In addition, member banks have interrupted DTC operations."
        text, changes = preserve_source_spellings(source, proposed)
        self.assertEqual(text, "In adition, mdember banks have interrupted DTC operations.")
        self.assertEqual({item["source"] for item in changes}, {"adition", "mdember"})

    def test_multiple_small_edits_in_a_run_and_word_insertions(self):
        text, _ = preserve_source_spellings("could btgin operations", "could soon begin operations")
        self.assertEqual(text, "could soon btgin operations")

    def test_case_punctuation_and_unchanged_text_are_not_spelling_changes(self):
        self.assertEqual(preserve_source_spellings("word, next", "Word; next"), ("Word; next", []))
        self.assertEqual(preserve_source_spellings("btgin", "btgin"), ("btgin", []))

    def test_small_genuine_recognition_errors_are_conservatively_retained(self):
        self.assertEqual(preserve_source_spellings("rednction", "reduction")[0], "rednction")

    def test_sensitive_changes_still_require_evidence(self):
        for evidence in ("", "   ", None, 123):
            with self.subTest(evidence=evidence):
                block = tagger.LogicalBlock(0, 1, "Paid $650,000.", "P", "body", [])
                _, warning = tagger.apply_review(block, "b1", {"b1": {
                    "type": "body", "text": "Paid $850,000.", "confidence": 0.99,
                    "sensitive_change_evidence": evidence,
                }})
                self.assertEqual(block.text, "Paid $650,000.")
                self.assertIn("sensitive text change rejected", warning)


def test_final_review_preserves_spelling_by_id_after_routing():
    import argparse
    from unittest.mock import patch
    spec = importlib.util.spec_from_file_location("spelling_reviewer", ROOT / "ocr" / "review.py")
    reviewer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reviewer)
    blocks = [{"id": "a", "text": "first"}, {"id": "b", "text": "adition"}]
    record = {"decisions": [{"id": "b", "text": "addition", "notes": ""}],
              "unreviewed_block_ids": ["a"]}
    with patch.object(reviewer, "review_page", return_value=record):
        result = reviewer.route_review(argparse.Namespace(review_model="single"), b"", 1, blocks, "")
    assert result["decisions"][0]["text"] == "adition"
    assert result["decisions"][0]["preserved_spellings"] == [{"source": "adition", "proposed": "addition"}]
    assert result["unreviewed_block_ids"] == ["a"]


def test_raw_protected_change_still_escalates_before_guard():
    import argparse
    from unittest.mock import patch
    spec = importlib.util.spec_from_file_location("spelling_routing_reviewer", ROOT / "ocr" / "review.py")
    reviewer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reviewer)
    blocks = [{"id": "a", "text": "Mdember", "type": "body", "protected_tokens": ["Mdember"], "position": {}}]
    def proposal(model):
        return {"review_model": model, "decisions": [{"id": "a", "type": "body", "text": "Member",
                "confidence": 1.0, "notes": "", "sensitive_change_evidence": "", "tilde_corrections": []}],
                "unreviewed_block_ids": []}
    config = argparse.Namespace(review_model="standard", advanced_review_model="advanced", review_similarity=0.97)
    with patch.object(reviewer, "review_page", side_effect=[proposal("standard"), proposal("advanced")]) as run, \
         patch.object(reviewer, "review_blocks", return_value=None):
        result = reviewer.route_review(config, b"", 1, blocks, "Mdember")
    assert run.call_count == 2
    assert "proposed-protected-change" in result["review_reasons"]
    assert result["decisions"][0]["text"] == "Mdember"


if __name__ == "__main__":
    unittest.main()
