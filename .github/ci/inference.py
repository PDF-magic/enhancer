"""Real primary AI inference: no mocks, no skips, no default model pull."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import fitz

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("model")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "scan.pdf"
        output = Path(folder) / "recognized.pdf"
        with fitz.open() as text, fitz.open() as scan:
            page = text.new_page(width=432, height=288)
            page.insert_text((36, 80), "Invoice total 123 dollars", fontsize=24)
            expected_number = page.search_for("123")[0]
            raster = page.get_pixmap(dpi=300)
            target = scan.new_page(width=432, height=288)
            target.insert_image(target.rect, pixmap=raster)
            scan.save(source)
        env = {**os.environ, "PDF_MAGIC_AI_EXTRACT_MODEL": args.model,
               "PDF_MAGIC_PERFORMANCE": "maximum"}
        subprocess.run([sys.executable, "-m", "ocrmypdf", "--plugin",
                        str(ROOT / "ocr/ai-ocr-plugin.py"), "--ocr-engine", "none",
                        "--pdf-renderer", "fpdf2", "--rasterizer", "pypdfium",
                        "--jobs", "1", "--output-type", "pdf", "--optimize", "0",
                        str(source), str(output)], cwd=ROOT, env=env, check=True,
                       timeout=1800)
        with fitz.open(output) as pdf:
            if len(pdf) != 1:
                raise RuntimeError("Expected exactly one recognized page")
            text = pdf[0].get_text().lower()
            for token in ("invoice", "123", "dollars"):
                if token not in text:
                    raise RuntimeError(f"Missing recognized token {token!r}: {text!r}")
            boxes = pdf[0].search_for("123")
            if not boxes:
                raise RuntimeError("Recognized number has no searchable position")
            # Region-to-word subdivision is approximate, but the invisible text
            # should still be near its printed location, not merely on the page.
            if not any(abs(box.x0 - expected_number.x0) < 60
                       and abs(box.y0 - expected_number.y0) < 40 for box in boxes):
                raise RuntimeError(f"Recognized number is misplaced: {boxes!r}; "
                                   f"expected near {expected_number!r}")
        print(f"Real recognition passed with {args.model}")


if __name__ == "__main__":
    main()
