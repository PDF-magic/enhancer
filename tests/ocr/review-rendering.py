"""Recover from review rasterizer crashes without reusing an earlier page."""
import argparse
import json
from io import BytesIO
import signal
import subprocess
from unittest.mock import patch

import fitz
from PIL import Image
import pytest

from ocr import review


@pytest.fixture
def two_page_pdf(tmp_path):
    path = tmp_path / "scan.pdf"
    with fitz.open() as document:
        document.new_page(width=72, height=72)
        page = document.new_page(width=100, height=50)
        page.draw_rect(fitz.Rect(10, 10, 40, 40), color=(0, 0, 0), fill=(0, 0, 0))
        document.save(path)
    return path


def test_ghostscript_success_keeps_primary_renderer(two_page_pdf, tmp_path):
    output = tmp_path / "page.png"
    with patch.object(review, "render_with_pdfium") as fallback:
        result = review.render_page(two_page_pdf, 2, output, 144)
    fallback.assert_not_called()
    assert result == output.read_bytes()
    with Image.open(BytesIO(result)) as image:
        assert image.mode == "L"
        assert image.size == (200, 100)


def test_sigtrap_recovers_current_page_not_previous_image(two_page_pdf, tmp_path, capsys):
    output = tmp_path / "page.png"
    Image.new("L", (17, 19), 255).save(output)

    def crashed(command, **kwargs):
        assert not output.exists()
        assert "-dFirstPage=2" in command and "-dLastPage=2" in command
        output.write_bytes(b"partial PNG")
        raise subprocess.CalledProcessError(-signal.SIGTRAP, command)

    with patch.object(review.subprocess, "run", side_effect=crashed):
        result = review.render_page(two_page_pdf, 2, output, 144)
    assert result == output.read_bytes()
    with Image.open(BytesIO(result)) as image:
        assert image.mode == "L"
        assert image.size == (200, 100)
        assert image.getpixel((40, 40)) < 20
    assert "trying PDFium" in capsys.readouterr().out


def test_success_without_new_png_also_recovers(two_page_pdf, tmp_path):
    output = tmp_path / "page.png"
    Image.new("L", (17, 19), 255).save(output)
    with patch.object(review.subprocess, "run", return_value=None):
        result = review.render_page(two_page_pdf, 2, output, 144)
    with Image.open(BytesIO(result)) as image:
        assert image.size == (200, 100)


def test_both_renderers_fail_without_leaving_partial_image(two_page_pdf, tmp_path):
    output = tmp_path / "page.png"

    def failed_fallback(*args):
        output.write_bytes(b"partial fallback")
        raise RuntimeError("PDFium failed")

    with patch.object(review.subprocess, "run", side_effect=FileNotFoundError("gs")), \
         patch.object(review, "render_with_pdfium", side_effect=failed_fallback):
        with pytest.raises(review.PageRenderError, match="Ghostscript.*PDFium failed"):
            review.render_page(two_page_pdf, 2, output, 144)
    assert not output.exists()


def test_failed_page_leaves_completed_checkpoint_for_resume(two_page_pdf, tmp_path, monkeypatch):
    checkpoint = tmp_path / "review.jsonl"
    saved = '{"page": 1}\n'
    checkpoint.write_text(saved)
    report = tmp_path / "tags.json"
    report.write_text(json.dumps({"pages": 2, "blocks": [{"page": 1}, {"page": 2}]}))
    args = argparse.Namespace(pdf=two_page_pdf, tagging_report=report, output=checkpoint,
                              resume=True, pages=None, dpi=180)
    monkeypatch.setattr(review.sys, "argv", ["review.py"])
    monkeypatch.delenv("PDF_MAGIC_PAUSE_LEASE", raising=False)
    with patch.object(review, "parse_args", return_value=args), \
         patch.object(review, "render_page", side_effect=review.PageRenderError("both failed")) as render, \
         patch.object(review, "route_review") as route:
        with pytest.raises(SystemExit, match="Page 2: both failed.*Completed page reviews were saved"):
            review.main()
    assert render.call_args.args[1] == 2
    route.assert_not_called()
    assert checkpoint.read_text() == saved
