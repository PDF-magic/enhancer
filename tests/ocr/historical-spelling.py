"""Replay measured raster evidence from a historical congressional scan.

See TODO.md for provenance, page numbers, settings, and limitations.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ocr.spelling import preserve_source_spellings
from ocr.word_confidence import attach_word_evidence, parse_tsv


# Tesseract 5.5.0, printed p. 59, 180 DPI, English. Only the two relevant
# contexts are transcribed here; the repeated ARBC context is intentional.
# Specialist text and review confidence are controlled test inputs, not
# recorded PaddleOCR or Ollama output.
OBSERVED = parse_tsv(
    "level\tconf\ttext\n"
    "5\t67.098816\tThe\n5\t91.371254\tmember\n5\t91.436241\tARBC\n"
    "5\t92.964500\tthe\n5\t92.652145\tfloundernig\n5\t92.750000\tARBC,\n"
    "5\t96.705360\tand\n5\t96.661385\tthrough\n5\t96.452560\tconsideration\n"
)


def replay(source, proposal):
    block = {"text": source}
    attach_word_evidence([block], OBSERVED, proposal)
    evidence = block["word_ocr"]
    result, preserved = preserve_source_spellings(source, proposal, evidence, 0.99)
    return result, evidence[1], preserved


def test_printed_transposition_retained_when_raster_context_is_ambiguous():
    source = "the floundernig ARBC"
    result, evidence, preserved = replay(source, "the floundering ARBC")
    assert result == source
    assert evidence["confidence"] is None
    assert preserved == [{"source": "floundernig", "proposed": "floundering"}]


def test_high_scoring_printed_word_not_normalized_by_reviewer():
    source = "and through consideration"
    result, evidence, preserved = replay(source, "and thorough consideration")
    assert result == source
    assert evidence["observed"] == "through"
    assert evidence["confidence"] == 0.96661385
    assert preserved


def test_injected_recognition_error_repaired_with_real_raster_score():
    source = "and throuqh consideration"  # Deliberately injected OCR error.
    reference = "and through consideration"
    result, evidence, preserved = replay(source, reference)
    assert result == reference
    assert evidence["confidence"] == 0.96661385
    assert not preserved
    assert preserve_source_spellings(source, reference)[0] == source
