"""AI recognition errors must propagate instead of using a different engine."""
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ai_failure_plugin", ROOT / "ocr/ai-ocr-plugin.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


@pytest.mark.parametrize("model, selected, forbidden", [
    (plugin.review.PADDLEOCR_MODEL, "paddle_regions", "ollama_regions"),
    ("custom:latest", "ollama_regions", "paddle_regions"),
])
def test_recognition_failure_is_not_replaced(tmp_path, monkeypatch, model, selected, forbidden):
    source = tmp_path / "page.png"
    Image.new("RGB", (100, 100), "white").save(source)
    monkeypatch.setenv("PDF_MAGIC_AI_EXTRACT_MODEL", model)
    monkeypatch.delenv("PDF_MAGIC_PAUSE_LEASE", raising=False)
    with patch.object(plugin, selected, side_effect=RuntimeError("extractor failed")) as chosen, \
         patch.object(plugin, forbidden) as alternate:
        with pytest.raises(RuntimeError, match="extractor failed"):
            plugin.AiOcrEngine.generate_ocr(source, None)
        chosen.assert_called_once()
        alternate.assert_not_called()


def test_plugin_rejects_builtin_recognition():
    with pytest.raises(RuntimeError, match="disable built-in"):
        plugin.get_ocr_engine(SimpleNamespace(ocr_engine="tesseract"))


def test_qwen25_pixel_coordinates_map_to_original_page(tmp_path, monkeypatch):
    source = tmp_path / "page.png"
    Image.new("RGB", (1800, 1200), "white").save(source)
    monkeypatch.setenv("PDF_MAGIC_AI_ENDPOINT", "http://localhost:11434/api/chat")

    def recognize(endpoint, model, prompt, pixels, schema, **kwargs):
        with Image.open(io.BytesIO(pixels)) as raster:
            width, height = raster.size
        assert width % 28 == height % 28 == 0
        assert 802816 <= width * height <= 1658944
        assert width > 1100
        assert f"width {width}, height {height}" in prompt
        assert schema["properties"]["regions"]["items"]["properties"]["bbox"]["items"]["maximum"] == width
        return json.dumps({"regions": [{"text": "Invoice 123", "bbox": [
            100, 200, 1100, 300]}]})

    with patch.object(plugin.review, "ollama_chat", side_effect=recognize) as call:
        regions = plugin.ollama_regions(source, "qwen2.5vl:3b", 1800, 1200)
    call.assert_called_once()
    box, text = regions[0]
    assert text == "Invoice 123"
    assert box == pytest.approx([100 * 1800 / 1232, 200 * 1200 / 812,
                                1100 * 1800 / 1232, 300 * 1200 / 812])


def test_other_models_keep_normalized_coordinates(tmp_path, monkeypatch):
    source = tmp_path / "page.png"
    Image.new("RGB", (1800, 1200), "white").save(source)
    monkeypatch.setenv("PDF_MAGIC_AI_ENDPOINT", "http://localhost:11434/api/chat")
    raw = json.dumps({"regions": [{"text": "Invoice", "bbox": [100, 200, 900, 300]}]})
    with patch.object(plugin.review, "ollama_chat", return_value=raw) as call:
        regions = plugin.ollama_regions(source, "qwen3-vl:8b", 1800, 1200)
    assert regions == [([180, 240, 1620, 360], "Invoice")]
    assert call.call_args.args[3] == source.read_bytes()


@pytest.mark.parametrize("box", [
    [0, 0, 1001, 200], [0, 0, 100, 801], [100, 0, 50, 100],
    [0, 10, 100, 10], [False, 0, 100, 100], [0, 0, float("nan"), 100],
    [0, 0, 100], ["0", 0, 100, 100], None,
])
def test_invalid_boxes_are_not_silently_repaired(box):
    raw = json.dumps({"regions": [{"text": "Invoice", "bbox": box}]})
    with pytest.raises(ValueError, match="Invalid Ollama OCR box"):
        plugin.parse_ollama_regions(raw, 1000, 800, 1800, 1200)


def test_invalid_response_retries_same_model_once(tmp_path, monkeypatch):
    source = tmp_path / "page.png"
    Image.new("RGB", (100, 100), "white").save(source)
    monkeypatch.setenv("PDF_MAGIC_AI_ENDPOINT", "http://localhost:11434/api/chat")
    invalid = json.dumps({"regions": [{"text": "Invoice", "bbox": [0, 0, 1001, 100]}]})
    valid = json.dumps({"regions": [{"text": "Invoice", "bbox": [0, 0, 500, 100]}]})
    with patch.object(plugin.review, "ollama_chat", side_effect=[invalid, valid]) as call:
        assert plugin.ollama_regions(source, "custom:latest", 100, 100) == [
            ([0, 0, 50, 10], "Invoice")]
    assert call.call_count == 2
    assert all(c.args[1] == "custom:latest" for c in call.call_args_list)
    assert "previous response was invalid" in call.call_args.args[2]
    with patch.object(plugin.review, "ollama_chat", return_value=invalid) as call:
        with pytest.raises(ValueError, match="Invalid Ollama OCR box"):
            plugin.ollama_regions(source, "custom:latest", 100, 100)
    assert call.call_count == 2
