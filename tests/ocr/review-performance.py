"""Performance profiles preserve model settings and pace review requests."""
from argparse import Namespace
import importlib.util
import json
from io import BytesIO
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("review", Path(__file__).resolve().parents[2] / "ocr" / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


class ReviewPerformanceTests(unittest.TestCase):
    def test_paddle_extraction_uses_local_page_image(self):
        args = Namespace(skip_extractor=False, extract_model=review.PADDLEOCR_MODEL)
        image_path = Path("page.png")
        with (
            patch.object(review, "paddleocr_pipeline") as pipeline,
            patch.object(review, "ollama_chat") as ollama,
            patch.object(review.time, "monotonic", side_effect=[0, 20]),
            patch.object(review.time, "sleep") as sleep,
            patch.dict(os.environ, {"PDF_MAGIC_PERFORMANCE": "balanced"}),
        ):
            predict = pipeline.return_value.predict
            predict.return_value = iter([SimpleNamespace(markdown={"markdown_texts": "Page text"})])
            self.assertEqual(review.extract_visual_text(args, b"image", image_path), "Page text")
            predict.assert_called_once_with(str(image_path))
            sleep.assert_called_once_with(2)
            ollama.assert_not_called()

    def test_custom_extractor_still_uses_ollama(self):
        args = Namespace(skip_extractor=False, extract_model="custom:latest", endpoint="http://localhost/chat")
        with patch.object(review, "paddleocr_pipeline") as pipeline, patch.object(
            review, "ollama_chat", return_value="<|token|>Page text"
        ) as ollama:
            self.assertEqual(review.extract_visual_text(args, b"image", Path("page.png")), "Page text")
            self.assertEqual(ollama.call_args.args[:2], (args.endpoint, args.extract_model))
            pipeline.assert_not_called()

    def test_pause_waits_for_resume_and_reports_both_states(self):
        with tempfile.TemporaryDirectory() as folder:
            lease = Path(folder) / "pause"
            lease.touch()
            with patch.dict(os.environ, {"PDF_MAGIC_PAUSE_LEASE": str(lease)}), patch.object(
                review.time, "sleep", side_effect=lambda _: lease.unlink()
            ) as sleep, patch("builtins.print") as report:
                review.wait_if_paused()
            sleep.assert_called_once_with(0.25)
            self.assertEqual([call.args[0] for call in report.call_args_list],
                             ["PDF_MAGIC_CONTROL paused", "PDF_MAGIC_CONTROL resumed"])

    def test_expired_or_missing_pause_lease_does_not_block(self):
        with tempfile.TemporaryDirectory() as folder:
            lease = Path(folder) / "pause"
            lease.touch()
            old = time.time() - 10
            os.utime(lease, (old, old))
            with patch.dict(os.environ, {"PDF_MAGIC_PAUSE_LEASE": str(lease)}), patch.object(
                review.time, "sleep"
            ) as sleep:
                review.wait_if_paused()
                lease.unlink()
                review.wait_if_paused()
            sleep.assert_not_called()

    def test_cooldown_profiles(self):
        for profile, expected in (("background", 10.0), ("balanced", 2.0), ("maximum", 0.0)):
            with self.subTest(profile=profile), patch.dict(os.environ, {"PDF_MAGIC_PERFORMANCE": profile}):
                self.assertEqual(review.review_cooldown(20), expected)

    def test_background_bounds(self):
        with patch.dict(os.environ, {"PDF_MAGIC_PERFORMANCE": "background"}):
            self.assertEqual(review.review_cooldown(0), 1)
            self.assertEqual(review.review_cooldown(1000), 30)

    def test_successful_request_paces_without_changing_inference_options(self):
        for profile, expected in (("background", 10.0), ("balanced", 2.0), ("maximum", 0.0)):
            for model, context, predict in (("deepseek-ocr:latest", 8192, 8192), ("gemma4:26b", 32768, 16384), ("gemma4:31b", 32768, 16384)):
                with self.subTest(profile=profile, model=model), \
                     patch.dict(os.environ, {"PDF_MAGIC_PERFORMANCE": profile}), \
                     patch.object(review.time, "monotonic", side_effect=[0.0, 20.0]), \
                     patch.object(review.time, "sleep") as sleep, \
                     patch.object(review.urllib.request, "urlopen", return_value=BytesIO(b'{"message":{"content":"reviewed"}}')) as send:
                    self.assertEqual(review.ollama_chat("http://localhost/chat", model, "prompt", b"image", ""), "reviewed")
                    options = json.loads(send.call_args.args[0].data)["options"]
                    self.assertEqual(options, {"temperature": 0, "num_ctx": context, "num_predict": predict})
                    if expected:
                        sleep.assert_called_once_with(expected)
                    else:
                        sleep.assert_not_called()


    def test_review_prompt_is_sent_to_actual_models_but_not_extractor(self):
        instructions = (Path(review.__file__).with_name("review-prompt.txt")).read_text(encoding="utf-8")
        self.assertIn("Treat the supplied page image as authoritative.", instructions)
        for model, schema in (("gemma4:26b", {"type": "object"}),
                              ("gemma4:31b", {"type": "object"}),
                              ("custom:latest", {"type": "object"}),
                              ("deepseek-ocr:latest", "")):
            with self.subTest(model=model), patch.dict(os.environ, {"PDF_MAGIC_PERFORMANCE": "maximum"}), \
                 patch.object(review.urllib.request, "urlopen", return_value=BytesIO(b'{"message":{"content":"reviewed"}}')) as send:
                review.ollama_chat("http://localhost/chat", model, "prompt", b"image", schema)
                payload = json.loads(send.call_args.args[0].data)
                self.assertEqual(payload["model"], model)
                self.assertEqual(payload["messages"][-1]["role"], "user")
                if schema:
                    self.assertEqual(payload["messages"][0], {"role": "system", "content": instructions})
                    self.assertEqual(payload["format"], schema)
                else:
                    self.assertEqual(len(payload["messages"]), 1)
                    self.assertNotIn("format", payload)
