"""Run repository discovery and fail on unexpected skips, xfails or empty runs."""
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)


class RequiredTests:
    def __init__(self):
        self.executed = 0
        self.unexpected = []

    def pytest_collectreport(self, report):
        if report.skipped:
            self.unexpected.append(f"collection skipped: {report.nodeid}: {report.longrepr}")

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.passed:
            self.executed += 1
        if report.skipped or hasattr(report, "wasxfail"):
            optional_book = (
                report.nodeid == "tests/ocr/reading-order-pdf.py::test_full_book_retag_twice_preserves_render_and_navigation"
                and not os.environ.get("PDF_MAGIC_BOOK")
                and "Set PDF_MAGIC_BOOK" in str(report.longrepr)
                and not hasattr(report, "wasxfail")
            )
            if not optional_book:
                self.unexpected.append(f"{report.nodeid}: {report.longrepr}")

    def pytest_sessionfinish(self, session, exitstatus):
        if not self.executed or self.unexpected:
            print("\nRequired regression coverage missing:", *self.unexpected, sep="\n")
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


if __name__ == "__main__":
    raise SystemExit(pytest.main(["-ra", *sys.argv[1:]], plugins=[RequiredTests()]))
