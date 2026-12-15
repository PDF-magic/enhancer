"""AI recognition errors must propagate instead of using a different engine."""
import importlib.util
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
