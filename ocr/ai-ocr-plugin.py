"""Use AI recognition (not Tesseract) in OCRmyPDF's page/grafting pipeline.

PaddleOCR-VL returns layout-region boxes and content. For multiline regions
we estimate line/word subdivisions; no pixel-accurate word boxes are claimed.
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image
from ocrmypdf import BoundingBox, OcrClass, OcrElement, hookimpl
from ocrmypdf.pluginspec import OcrEngine, OrientationConfidence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ocr import review


class TableText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.parts.append(" ")
        elif tag == "tr":
            self.parts.append("\n")


def plain_text(content):
    if re.search(r"<table\b", content, flags=re.I):
        parser = TableText()
        parser.feed(content)
        content = "".join(parser.parts)
    return content.strip()


def paddle_regions(image):
    results = list(review.paddleocr_pipeline().predict(
        str(image), use_doc_orientation_classify=False,
        use_doc_unwarping=False, use_layout_detection=True,
        format_block_content=False, merge_layout_blocks=False,
    ))
    if len(results) != 1:
        raise ValueError("PaddleOCR must return exactly one result for the page image")
    data = results[0].json
    blocks = data.get("res", data).get("parsing_res_list")
    if not isinstance(blocks, list):
        raise ValueError("PaddleOCR result has no parsing_res_list")
    return [(block["block_bbox"], plain_text(block["block_content"]))
            for block in blocks if block.get("block_content")
            and block.get("block_label") not in ("image", "chart")]


def ollama_box_input(image, model, width, height):
    """Return image bytes and the model's coordinate frame, not the PDF frame."""
    family = model.rsplit("/", 1)[-1].split(":", 1)[0].lower()
    if family not in ("qwen2.5vl", "qwen2.5-vl"):
        return image.read_bytes(), 1000, 1000, "normalized 0–1000 image coordinates"

    # Qwen2.5-VL grounds in resized input pixels, unlike Qwen2/Qwen3-VL.
    # https://github.com/QwenLM/Qwen3-VL/issues/676
    # Supply a patch-aligned raster within the usual vision pixel budget
    # so the backend need not resize it again. Map back to the original page.
    ratio = min(16, max(1 / 16, width / height))
    frame_width = 28 * round(math.sqrt(1_000_000 * ratio) / 28)
    frame_height = 28 * round(math.sqrt(1_000_000 / ratio) / 28)
    with Image.open(image) as source:
        raster = source.convert("RGB").resize(
            (frame_width, frame_height), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        raster.save(buffer, format="PNG")
    return (buffer.getvalue(), frame_width, frame_height,
            f"absolute image pixel coordinates (width {frame_width}, height {frame_height})")


def ollama_regions(image, model, width, height):
    pixels, frame_width, frame_height, coordinates = ollama_box_input(
        image, model, width, height)
    endpoint = os.environ.get("PDF_MAGIC_AI_ENDPOINT") or review.ollama_endpoint()
    schema = {
        "type": "object",
        "properties": {"regions": {"type": "array", "items": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "bbox": {
                "type": "array", "items": {"type": "number", "minimum": 0,
                                             "maximum": max(frame_width, frame_height)},
                "minItems": 4, "maxItems": 4}},
            "required": ["text", "bbox"], "additionalProperties": False}}},
        "required": ["regions"], "additionalProperties": False,
    }
    prompt = ("Perform OCR on this page. Return every visible text region in reading order, "
              "with exact transcription and bounding box [left, top, right, bottom] "
              f"in {coordinates}, origin top left. "
              f"Require 0 <= left < right <= {frame_width} and "
              f"0 <= top < bottom <= {frame_height}. Prefer separate "
              "lines when possible. Preserve numbers and punctuation. Do not invent text. "
              "Return an empty regions list only for a genuinely text-free page.")
    for attempt in range(2):
        raw = review.ollama_chat(endpoint, model, prompt, pixels, schema,
                                 include_review_prompt=False)
        try:
            return parse_ollama_regions(raw, frame_width, frame_height, width, height)
        except ValueError:
            if attempt:
                raise
            # Do not guess coordinate units, discard text, or switch OCR engines.
            prompt += (" Your previous response was invalid. Return the entire page again "
                       "with four finite, ordered coordinates within the stated image bounds.")


def parse_ollama_regions(raw, frame_width, frame_height, width, height):
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("regions"), list):
        raise ValueError("Ollama OCR did not return a regions list")
    result = []
    for index, region in enumerate(data["regions"]):
        if not isinstance(region, dict) or not isinstance(region.get("text"), str):
            raise ValueError(f"Invalid Ollama OCR text in region {index}")
        box = region.get("bbox")
        if (not isinstance(box, list) or len(box) != 4
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
                or not (0 <= box[0] < box[2] <= frame_width
                        and 0 <= box[1] < box[3] <= frame_height)):
            raise ValueError(f"Invalid Ollama OCR box in region {index} "
                             f"for coordinate frame {frame_width}x{frame_height}")
        result.append(([box[0]*width/frame_width, box[1]*height/frame_height,
                        box[2]*width/frame_width, box[3]*height/frame_height],
                       region["text"]))
    return result


def region_lines(regions, width, height):
    """Convert region boxes into ordered OCR line/word trees."""
    lines = []
    transcript = []
    for box, text in regions:
        if not isinstance(text, str):
            raise ValueError("AI OCR text must be a string")
        if not text.strip():
            continue
        if len(box) != 4 or any(not math.isfinite(float(value)) for value in box):
            raise ValueError("Invalid AI OCR region box")
        x0, y0, x1, y1 = map(float, box)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(width, x1), min(height, y1)
        if x1 <= x0 or y1 <= y0:
            raise ValueError("Empty AI OCR region box")
        rows = [row.split() for row in text.splitlines() if row.strip()]
        if not rows:
            continue
        step = (y1-y0)/len(rows)
        for i, words in enumerate(rows):
            top, bottom = y0+i*step, y0+(i+1)*step
            total = sum(len(word) for word in words) + len(words)-1
            scale = (x1-x0)/total
            offset = 0
            children = []
            for word in words:
                left = x0+offset*scale
                right = x0+(offset+len(word))*scale
                children.append(OcrElement(ocr_class=OcrClass.WORD,
                    bbox=BoundingBox(left, top, right, bottom), text=word))
                offset += len(word)+1
            lines.append(OcrElement(ocr_class=OcrClass.LINE,
                bbox=BoundingBox(x0, top, x1, bottom), children=children))
            transcript.append(" ".join(words))
    return lines, "\n".join(transcript)


class AiOcrEngine(OcrEngine):
    @staticmethod
    def version():
        return "1"

    @staticmethod
    def creator_tag(options):
        return "Enhancer AI OCR"

    def __str__(self):
        return "Enhancer AI OCR"

    @staticmethod
    def languages(options):
        return {"eng"}

    @staticmethod
    def get_orientation(input_file, options):
        return OrientationConfidence(angle=0, confidence=0.0)

    @staticmethod
    def supports_generate_ocr():
        return True

    @staticmethod
    def generate_ocr(input_file, options, page_number=0):
        review.wait_if_paused()
        with Image.open(input_file) as image:
            width, height = image.size
            dpi = image.info.get("dpi", (300, 300))[0]
        model = os.environ.get("PDF_MAGIC_AI_EXTRACT_MODEL", review.PADDLEOCR_MODEL)
        regions = (paddle_regions(input_file) if model == review.PADDLEOCR_MODEL
                   else ollama_regions(input_file, model, width, height))
        lines, text = region_lines(regions, width, height)
        page = OcrElement(ocr_class=OcrClass.PAGE, bbox=BoundingBox(0, 0, width, height),
                          dpi=dpi, page_number=page_number, children=lines)
        return page, text + "\n" if text else ""

    @staticmethod
    def generate_hocr(input_file, output_hocr, output_text, options):
        raise RuntimeError("Enhancer AI OCR requires OCRmyPDF's fpdf2 OCR-tree renderer")

    @staticmethod
    def generate_pdf(input_file, output_pdf, output_text, options):
        raise RuntimeError("Enhancer AI OCR requires OCRmyPDF's fpdf2 OCR-tree renderer")


class OcrPageProgress:
    def __init__(self, *, total=None, desc=None, unit=None, **kwargs):
        self.total = total if desc == "Image processing" and unit == "page" else None
        self.current = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def update(self, n=1, *, completed=None):
        previous_page = int(self.current)
        self.current = self.current + n if completed is None else completed
        page = int(self.current)
        # OCRmyPDF advances by half a page before grafting, and completes the
        # page after its image and recognized text have been grafted.
        if self.total and previous_page < page <= self.total:
            try:
                print(f"PDF_MAGIC_PROGRESS ocr {page}/{self.total}", file=sys.stderr, flush=True)
            except BrokenPipeError:
                self.total = None


@hookimpl(tryfirst=True)
def get_progressbar_class():
    # The native host needs page events even when stderr is a pipe.
    if os.environ.get("PDF_MAGIC_OCR_PROGRESS") == "1":
        return OcrPageProgress


@hookimpl(tryfirst=True)
def get_ocr_engine(options):
    # 'none' disables built-in OCR dependencies. This explicit plugin replaces
    # that engine with AI recognition; never let Tesseract act as a fallback.
    if options is None or options.ocr_engine == "none":
        return AiOcrEngine()
    raise RuntimeError("Enhancer AI OCR must disable built-in OCR engines")
