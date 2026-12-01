"""Performance profiles preserve model settings and pace review requests."""
import importlib.util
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
