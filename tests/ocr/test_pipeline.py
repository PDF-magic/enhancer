"""Synthetic end-to-end fixtures; no network or AI weights."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import fitz
import pikepdf
import pytest

ROOT = Path(__file__).resolve().parents[2]


def run(*args):
    return subprocess.run(args, cwd=ROOT, check=True, timeout=180,
                          capture_output=True, text=True)


def make_scan(path):
    with fitz.open() as text, fitz.open() as scan:
        for sentence in ("Regression sample one", "Regression sample two"):
            page = text.new_page(width=432, height=288)
            page.insert_text((36, 75), sentence, fontsize=24)
            page.insert_text((36, 125), "The amount is 123 dollars.", fontsize=18)
            image = page.get_pixmap(dpi=300, alpha=False)
            target = scan.new_page(width=432, height=288)
            target.insert_image(target.rect, pixmap=image)
        scan.save(path)


def test_ordinary_ocr(tmp_path, monkeypatch):
    if os.environ.get("PDF_MAGIC_EXPECT_NO_AI") == "1":
        assert importlib.util.find_spec("paddleocr") is None
        assert importlib.util.find_spec("paddle") is None
        assert shutil.which("ollama") is None
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:1")
    monkeypatch.setenv("PDF_MAGIC_PERFORMANCE", "background")
    source, output = tmp_path / "scan.pdf", tmp_path / "searchable.pdf"
    make_scan(source)
    original = source.read_bytes()
    run("bash", str(ROOT / "ocr/scan.sh"), str(source), str(output),
        "--title", "Regression fixture", "--language", "en-US")
    assert source.read_bytes() == original
    assert not output.with_suffix(".review.jsonl").exists()
    with fitz.open(source) as before, fitz.open(output) as after:
        assert len(before) == len(after) == 2
        for page, word in zip(after, ("one", "two")):
            assert f"Regression sample {word}" in page.get_text()
            boxes = page.search_for("Regression")
            assert len(boxes) == 1
            assert 25 < boxes[0].x0 < 50 and 45 < boxes[0].y0 < 85
        # Invisible OCR and lossless tagging should not change the scan pixels.
        for a, b in zip(before, after):
            assert a.get_pixmap(dpi=96).samples == b.get_pixmap(dpi=96).samples
    with pikepdf.open(output) as pdf:
        assert pdf.Root.StructTreeRoot
        assert bool(pdf.Root.MarkInfo.Marked)
        assert str(pdf.Root.Lang) == "en-US"
        assert str(pdf.docinfo.Title) == "Regression fixture"
    assert "Regression sample two" in output.with_suffix(".txt").read_text()
    assert json.loads(output.with_suffix(".tagging.json").read_text())["blocks"]
    # Refuse to overwrite published output.
    completed = output.read_bytes()
    with pytest.raises(subprocess.CalledProcessError):
        run("bash", str(ROOT / "ocr/scan.sh"), str(source), str(output))
    assert output.read_bytes() == completed


def test_lossless_compression(tmp_path):
    source, output = tmp_path / "scan.pdf", tmp_path / "compressed.pdf"
    make_scan(source)
    original = source.read_bytes()
    report = tmp_path / "compression.json"
    run(sys.executable, str(ROOT / "compression/images.py"),
        str(source), str(output), "--report", str(report))
    assert source.read_bytes() == original
    stats = json.loads(report.read_text())
    assert stats["decoded_image_sha256_match"] is True
    assert stats["images_verified"] == 2
    assert stats["pages"] == 2
    run("qpdf", "--check", str(output))
    with fitz.open(source) as before, fitz.open(output) as after:
        assert len(before) == len(after) == 2
        for a, b in zip(before, after):
            assert a.rect == b.rect
            assert a.get_pixmap(dpi=144).samples == b.get_pixmap(dpi=144).samples
    with pytest.raises(subprocess.CalledProcessError):
        run(sys.executable, str(ROOT / "compression/images.py"),
            str(source), str(output), "--report", str(report))


def test_unicode_retag_preserves_bookmarks_and_rendering(tmp_path):
    source = tmp_path / "native.pdf"
    tagged = tmp_path / "tagged.pdf"
    output = tmp_path / "retagged.pdf"
    with fitz.open() as doc:
        for _ in range(2):
            page = doc.new_page(width=432, height=288)
            page.insert_text((36, 75), "Café déjà vu.", fontsize=18)
        doc.set_metadata({"title": "Résumé"})
        doc.save(source)
    run(sys.executable, str(ROOT / "ocr/tag.py"), str(source), str(tagged),
        "--title", "Résumé")
    with pikepdf.open(tagged, allow_overwriting_input=True) as pdf:
        with pdf.open_outline() as outline:
            outline.root.clear()
            outline.root.append(pikepdf.OutlineItem("Café", 0))
            outline.root.append(pikepdf.OutlineItem("Résumé", 1))
        pdf.save(tagged)
    run(sys.executable, str(ROOT / "ocr/tag.py"), str(tagged), str(output), "--retag")
    run("qpdf", "--check", str(output))
    with fitz.open(tagged) as before, fitz.open(output) as after:
        assert len(before) == len(after) == 2
        assert before.metadata == after.metadata
        assert before.get_toc() == after.get_toc() == [[1, "Café", 1], [1, "Résumé", 2]]
        for a, b in zip(before, after):
            assert "Café déjà vu." in b.get_text()
            assert a.search_for("Café") == b.search_for("Café")
            assert a.get_pixmap(dpi=144).samples == b.get_pixmap(dpi=144).samples
    with pikepdf.open(output) as pdf:
        assert pdf.Root.StructTreeRoot
        assert str(pdf.docinfo.Title) == "Résumé"
