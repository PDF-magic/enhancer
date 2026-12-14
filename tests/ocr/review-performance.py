"""Performance profiles preserve model settings and pace review requests."""
import importlib.util
import json
from io import BytesIO
import os
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("review", Path(__file__).resolve().parents[2] / "ocr" / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


class ReviewPerformanceTests(unittest.TestCase):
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
            for model, context, predict in (("deepseek-ocr:latest", 8192, 8192), ("pdfmagic-reviewer:latest", 32768, 16384)):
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
