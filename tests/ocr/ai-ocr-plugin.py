"""No model weights required: exercise AI region-to-PDF pipeline using fixtures."""
import importlib.util
import os
import subprocess
import sys
import json
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

ocrmypdf = pytest.importorskip("ocrmypdf")
from ocrmypdf import OcrClass

PLUGIN = Path(__file__).resolve().parents[2] / "ocr" / "ai-ocr-plugin.py"
spec = importlib.util.spec_from_file_location("enhancer_ai_ocr", PLUGIN)
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


def test_model_regions_build_text_and_positions(tmp_path):
    image = tmp_path / "page.png"
    Image.new("RGB", (1000, 1000), "white").save(image, dpi=(300, 300))
    with patch.object(plugin, "paddle_regions", return_value=[([10, 20, 510, 120], "AI text\nSecond line")]) as paddle, patch.object(plugin, "ollama_regions") as ollama, patch.dict(os.environ, {"PDF_MAGIC_AI_EXTRACT_MODEL": plugin.review.PADDLEOCR_MODEL}):
        page, text = plugin.AiOcrEngine.generate_ocr(image, None)
    assert page.ocr_class == OcrClass.PAGE
    assert text == "AI text\nSecond line\n"
    assert len(page.lines) == 2
    assert len(page.words) == 4
    paddle.assert_called_once_with(image)
    ollama.assert_not_called()


def test_custom_extractor_never_runs_paddle(tmp_path):
    image = tmp_path / "page.png"
    Image.new("RGB", (100, 100), "white").save(image)
    with patch.object(plugin, "ollama_regions", return_value=[([1, 1, 90, 10], "Custom")]) as ollama, patch.object(plugin, "paddle_regions") as paddle, patch.dict(os.environ, {"PDF_MAGIC_AI_EXTRACT_MODEL": "custom:latest"}):
        _, text = plugin.AiOcrEngine.generate_ocr(image, None)
    assert text == "Custom\n"
    ollama.assert_called_once_with(image, "custom:latest", 100, 100)
    paddle.assert_not_called()


def test_invalid_boxes_are_not_silently_replaced():
    with pytest.raises(ValueError):
        plugin.region_lines([([50, 20, 10, 100], "text")], 100, 100)

def test_ai_plugin_grafts_searchable_text_and_tagger_reads_it(tmp_path):
    """Exercise the actual OCRmyPDF CLI and the existing tagger, no Tesseract."""
    pytest.importorskip("pypdfium2")
    from pdfminer.high_level import extract_text

    source = tmp_path / "source.pdf"
    output = tmp_path / "ocr.pdf"
    tagged = tmp_path / "tagged.pdf"
    report = tmp_path / "tagging.json"
    Image.new("RGB", (1000, 1000), "white").save(source, resolution=300)
    # The fixture provides a deterministic model result, but keeps the actual
    # engine selection, OCR tree, PDF renderer, grafting, and tagger in play.
    fixture = tmp_path / "fixture_engine.py"
    fixture.write_text(
        "import importlib.util\n"
        "from ocrmypdf import hookimpl\n"
        f"spec = importlib.util.spec_from_file_location('enhancer_ai_ocr', {str(PLUGIN)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "module.paddle_regions = lambda image: [([100, 200, 800, 260], 'Primary AI text')]\n"
        "get_progressbar_class = module.get_progressbar_class\n"
        "@hookimpl(tryfirst=True)\n"
        "def get_ocr_engine(options):\n"
        "    return module.get_ocr_engine(options)\n"
    )
    lease, log = tmp_path / "pause", tmp_path / "ocr.log"
    env = {**os.environ, "PDF_MAGIC_AI_EXTRACT_MODEL": plugin.review.PADDLEOCR_MODEL,
           "PDF_MAGIC_OCR_PROGRESS": "1", "PDF_MAGIC_PAUSE_LEASE": str(lease)}
    command = [sys.executable, "-m", "ocrmypdf", "--plugin", str(fixture),
               "--ocr-engine", "none", "--pdf-renderer", "fpdf2", "--rasterizer", "pypdfium", "--jobs", "1",
               "--output-type", "pdf", "--optimize", "0", str(source), str(output)]
    lease.touch()
    with log.open("w") as transcript, subprocess.Popen(
        command, env=env, stdout=transcript, stderr=subprocess.STDOUT,
    ) as process:
        try:
            deadline = time.monotonic() + 15
            while "PDF_MAGIC_CONTROL paused" not in log.read_text():
                assert process.poll() is None, log.read_text()
                assert time.monotonic() < deadline, log.read_text()
                lease.touch()
                time.sleep(0.05)
            assert "PDF_MAGIC_PROGRESS ocr 1/1" not in log.read_text()
            lease.unlink()
            assert process.wait(timeout=15) == 0, log.read_text()
        finally:
            if process.poll() is None:
                process.kill()
    markers = [line for line in log.read_text().splitlines() if line.startswith("PDF_MAGIC_")]
    assert markers == ["PDF_MAGIC_CONTROL paused", "PDF_MAGIC_CONTROL resumed", "PDF_MAGIC_PROGRESS ocr 1/1"]
    assert "Primary AI text" in " ".join(extract_text(output).split())
    subprocess.run([sys.executable, str(PLUGIN.with_name("tag.py")),
                    str(output), str(tagged), "--report", str(report)], check=True)
    assert "Primary AI text" in " ".join(
        block["text"] for block in json.loads(report.read_text())["blocks"]
    )


def test_flattened_paragraph_uses_raster_line_positions(tmp_path):
    image = tmp_path / "paragraph.png"
    raster = Image.new("RGB", (600, 240), "white")
    draw = ImageDraw.Draw(raster)
    draw.rectangle((45, 35, 144, 54), fill="black")
    draw.rectangle((160, 35, 259, 54), fill="black")
    draw.rectangle((75, 105, 174, 124), fill="black")
    raster.save(image)
    with patch.object(plugin, "paddle_regions", return_value=[
        ([20, 15, 550, 200], "First words Third")
    ]), patch.dict(os.environ, {"PDF_MAGIC_AI_EXTRACT_MODEL": plugin.review.PADDLEOCR_MODEL}):
        page, text = plugin.AiOcrEngine.generate_ocr(image, None)
    assert text == "First words\nThird\n"
    assert len(page.lines) == 2
    assert len(page.words) == 3
    assert page.lines[0].bbox == plugin.BoundingBox(45, 35, 260, 55)
    assert page.lines[1].bbox == plugin.BoundingBox(75, 105, 175, 125)
    assert page.words[2].bbox == plugin.BoundingBox(75, 105, 175, 125)


def test_flattened_drop_cap_does_not_join_the_first_three_lines(tmp_path):
    image = tmp_path / "drop-cap.png"
    raster = Image.new("RGB", (600, 260), "white")
    draw = ImageDraw.Draw(raster)
    draw.rectangle((40, 38, 103, 122), fill="black")
    for index in range(6):
        top = 35 + 35 * index
        for x in range(135 if index < 3 else 40, 540, 44):
            draw.rectangle((x, top, x + 31, top + 19), fill="black")
    raster.save(image)
    words = "It took a financial crisis to bring these different groups together They needed multiple printed lines of prose in the scan which the model returned on one line only"
    with patch.object(plugin, "paddle_regions", return_value=[
        ([35, 30, 575, 240], words)
    ]), patch.dict(os.environ, {"PDF_MAGIC_AI_EXTRACT_MODEL": plugin.review.PADDLEOCR_MODEL}):
        page, text = plugin.AiOcrEngine.generate_ocr(image, None)
    assert text.split() == words.split()
    assert len(page.lines) == 6
    assert [(line.bbox.top, line.bbox.bottom) for line in page.lines] == [
        (35 + 35 * index, 55 + 35 * index) for index in range(6)
    ]
    assert page.lines[0].bbox.left == 40
    assert page.lines[1].bbox.left == page.lines[2].bbox.left == 135
    assert page.lines[3].bbox.left == 40


def test_geometry_only_slope_preserves_paddle_tokens_and_calls_tsv_once():
    raster = Image.new("L", (600, 240), "white")
    draw = ImageDraw.Draw(raster)
    words = ["The", "first", "printed", "line,", "the", "second", "printed", "line!"]
    observed = []
    for i, word in enumerate(words):
        row, col = divmod(i, 4)
        x, y = 40 + 88 * col, 120 + 28 * row - 9 * col
        box = x, y, x + 78, y + 18
        draw.rectangle(box, fill="black")
        observed.append(((1, 1, row), plugin.line_geometry.key(word), box, 92.0))
    # A dark mark crosses the gap, collapsing the full-width projection.
    draw.rectangle((32, 100, 39, 151), fill="black")
    words[0] = "THE"
    words[5] = "secand"
    region = [25, 75, 400, 195]
    with patch.object(plugin.line_geometry, "page_words", return_value=observed) as tsv:
        lines, transcript = plugin.region_lines([(region, " ".join(words))] * 2, *raster.size, raster,
                                                 image_path="fixture.png")
    tsv.assert_called_once_with("fixture.png", raster.size)
    assert len(lines) == 4
    assert transcript.split() == words * 2
    assert lines[0].baseline.slope < -0.09
    assert lines[1].children[1].bbox == plugin.BoundingBox(*observed[5][2])


def test_missing_tesseract_preserves_fallback_geometry():
    raster = Image.new("L", (600, 240), "white")
    ImageDraw.Draw(raster).rectangle((45, 35, 144, 84), fill="black")
    region = ([20, 15, 550, 200], "First tokens would stay wholly as recognized")
    fallback = plugin.region_lines([region], *raster.size, raster)
    with patch.object(plugin.line_geometry.subprocess, "run", side_effect=FileNotFoundError) as tsv:
        lines, text = plugin.region_lines([region], *raster.size, raster, image_path="fixture.png")
    tsv.assert_called_once()
    assert (lines, text) == fallback


def test_unrelated_tsv_words_are_not_used_as_geometry():
    observed = [((1, 1, i // 2), word, (10 * i, 30 * (i // 2), 10 * i + 9, 30 * (i // 2) + 20), 99.0)
                for i, word in enumerate("other data other data".split())]
    assert plugin.line_geometry.match_region((0, 0, 100, 100), "only original OCR text".split(), observed, 1) == []


def test_cross_row_hyphen_and_terminal_note_keep_source_tokens():
    recognized = "The scanned page ultimately preserves its visible order $^{2}$".split()
    rows = ["The scanned page ulti-", "mately preserves its visible order"]
    observed = []
    for index, text in enumerate(rows):
        for i, word in enumerate(text.split()):
            box = (10 + 30 * i, 30 * index, 35 + 30 * i, 30 * index + 20)
            observed.append(((1, 1, index), plugin.line_geometry.key(word), box, 95, word.endswith("-")))
    matched = plugin.line_geometry.match_region((0, 0, 200, 100), recognized, observed, 1)
    assert [[word for word, _ in entries] for entries in matched] == [recognized[:4], recognized[4:]]
    assert matched[0][-1][1] == observed[3][2]
    observed[3] = (*observed[3][:-1], False)
    assert not plugin.line_geometry.match_region((0, 0, 200, 100), recognized, observed, 1)


@pytest.mark.parametrize("first", ["ulti-", "ra"])
def test_hyphen_anchors_and_inline_note_keep_source_text(first):
    recognized = "The third long printed discussion ultimately preserves $ ^{3} $ all words and their punctuation.".split()
    raster_rows = [f"The third long printed discussion {first}", "mately preserves all words and their punctuation."]
    observed = []
    for index, text in enumerate(raster_rows):
        for i, word in enumerate(text.split()):
            box = (10 + 30 * i, 30 * index, 35 + 30 * i, 30 * index + 20)
            observed.append(((1, 1, index), plugin.line_geometry.key(word), box, 95, word.endswith("-")))
    matched = plugin.line_geometry.match_region((0, 0, 250, 100), recognized, observed, 1)
    assert [[word for word, _ in entries] for entries in matched] == [recognized[:6], recognized[6:]]
    unsafe = recognized.copy()
    unsafe[8] = "missing"
    assert not plugin.line_geometry.match_region((0, 0, 220, 100), unsafe, observed, 1)


def test_inline_superscript_with_one_article_at_corroborated_row_break():
    recognized = "Several other investors attended. $ ^{2} $ A large group joined the conversation last Thursday evening.".split()
    observed = []
    for index, text in enumerate(["Several other investors attended.", "large group joined the conversation last Thursday evening."]):
        for i, word in enumerate(text.split()):
            box = (10 + 30 * i, 30 * index, 35 + 30 * i, 30 * index + 20)
            observed.append(((1, 1, index), plugin.line_geometry.key(word), box, 95, False))
    matched = plugin.line_geometry.match_region((0, 0, 250, 100), recognized, observed, 1)
    assert [[word for word, _ in entries] for entries in matched] == [recognized[:8], recognized[8:]]
    recognized[7] = "missing"
    assert not plugin.line_geometry.match_region((0, 0, 250, 100), recognized, observed, 1)
