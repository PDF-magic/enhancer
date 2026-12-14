import json

import pikepdf

from ocr.metadata import apply_metadata, metadata_details
from ocr.tag import load_review_records, review_model_names


def test_model_metadata_roundtrip(tmp_path):
    report = tmp_path / "review.jsonl"
    records = [
        {"extract_model": "deepseek-ocr:latest", "review_model": "pdfmagic-reviewer:latest"},
        {"extract_model": "deepseek-ocr:latest", "review_model": "pdfmagic-reviewer:latest"},
    ]
    report.write_text("\n".join(json.dumps(record) for record in records))
    names = review_model_names(load_review_records(report))
    output = tmp_path / "enhanced.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page()
        apply_metadata(pdf, "Author", source_url="https://example.org/source.pdf", model_names=names)
        pdf.save(output)
    with pikepdf.open(output) as pdf:
        details = metadata_details(pdf)
        assert details["extract_model"] == "deepseek-ocr:latest"
        assert details["review_model"] == "pdfmagic-reviewer:latest"
        assert details["href"] == "https://example.org/source.pdf"
        apply_metadata(pdf, "Author", original=details)
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as metadata:
            assert metadata["pdfmagic:ExtractionModel"] == "deepseek-ocr:latest"
            assert metadata["pdfmagic:ReviewModel"] == "pdfmagic-reviewer:latest"
        apply_metadata(pdf, "Author", model_names=review_model_names([
            {"extract_model": None, "review_model": "review-only"}
        ]))
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as metadata:
            assert "pdfmagic:ExtractionModel" not in metadata
            assert metadata["pdfmagic:ReviewModel"] == "review-only"


def test_review_model_names_from_mixed_or_legacy_records():
    assert review_model_names([]) == {}
    assert review_model_names([{"decisions": []}]) == {}
    assert review_model_names([
        {"extract_model": "extract-a", "review_model": "review-a"},
        {"extract_model": "extract-b", "review_model": "review-a"},
        {"extract_model": "extract-a", "review_model": "review-b"},
    ]) == {
        "extract_model": "extract-a, extract-b",
        "review_model": "review-a, review-b",
    }
