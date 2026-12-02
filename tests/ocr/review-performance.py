"""Performance profiles preserve model settings and pace review requests."""
import importlib.util
import json
from io import BytesIO
import os
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("review", Path(__file__).resolve().parents[2] / "ocr" / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


class ReviewPerformanceTests(unittest.TestCase):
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
            for model, context, predict in (("deepseek-ocr:latest", 8192, 8192), ("sec-ocr-review:latest", 32768, 16384)):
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
