"""Use AI recognition (not Tesseract) in OCRmyPDF's page/grafting pipeline.

PaddleOCR-VL returns layout-region boxes and content. For multiline regions
we recover line bands from the raster and estimate word subdivisions; no
pixel-accurate word boxes are claimed.
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import statistics
import sys
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image
from ocrmypdf import BoundingBox, OcrClass, OcrElement, hookimpl
from ocrmypdf.models.ocr_element import Baseline
from ocrmypdf.pluginspec import OcrEngine, OrientationConfidence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ocr import line_geometry, review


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


def ink_bands(pixels, width, start, stop, left, minimum):
    """Collect vertical runs of ink in a horizontal slice of the mask."""
    bands = []
    for y in range(start, stop):
        if pixels[y*width+left:(y+1)*width].count(255) < minimum:
            continue
        if bands and y - bands[-1][1] <= 2:
            bands[-1][1] = y + 1
        else:
            bands.append([y, y + 1])
    return [(top, bottom) for top, bottom in bands if bottom - top >= 3]


def split_initial_drop_cap(pixels, width, bands, minimum):
    """Recover a first band merged by a tall initial in the left margin."""
    if len(bands) < 3:
        return None
    top, bottom = bands[0]
    typical = statistics.median(end - start for start, end in bands[1:])
    if bottom - top < 2.25 * typical:
        return None

    # Look only in the body to the right of a potential initial. Do not
    # replace the ordinary projection anywhere else in the paragraph.
    inset = max(1, round(width * 0.16))
    split = ink_bands(pixels, width, top, bottom, inset, minimum)
    if not 2 <= len(split) <= 5:
        return None
    if any(not 0.55 * typical <= end - start <= 1.55 * typical for start, end in split):
        return None
    if split[0][0] - top > typical or bottom - split[-1][1] > typical:
        return None

    # Require real ink in the left slice in each newly exposed gap. This
    # distinguishes a tall glyph bridging ordinary lines from a projection
    # split caused just by cropping away short or indented text.
    for (_, end), (start, _) in zip(split, split[1:]):
        if not any(
            pixels[y*width:y*width+inset].count(255) >= minimum
            for y in range(end, start)
        ):
            return None
    return split, inset


def raster_lines(image, box):
    """Find horizontal ink bands without recognizing any additional text."""
    x0, y0, x1, y1 = box
    left, top = math.floor(x0), math.floor(y0)
    crop = image.crop((left, top, math.ceil(x1), math.ceil(y1)))
    # Use the region's median intensity as its background.
    halfway = crop.width * crop.height / 2
    count = 0
    for background, frequency in enumerate(crop.histogram()):
        count += frequency
        if count >= halfway:
            break
    if background < 48:
        return []
    mask = crop.point(lambda value: 255 if value < background - 40 else 0)
    pixels = mask.tobytes()
    minimum = max(2, round(crop.width * 0.002))
    bands = ink_bands(pixels, crop.width, 0, crop.height, 0, minimum)
    segments = [(0, start, end) for start, end in bands]
    initial = split_initial_drop_cap(pixels, crop.width, bands, minimum)
    if initial is not None:
        split, inset = initial
        # Keep the initial in the first line's horizontal span; exclude
        # its ink from subsequent lines' left bounds.
        segments[:1] = [(0 if index == 0 else inset, start, end)
                        for index, (start, end) in enumerate(split)]
    result = []
    for inset, start, end in segments:
        bounds = mask.crop((inset, start, crop.width, end)).getbbox()
        if bounds:
            result.append((max(x0, left + inset + bounds[0]), max(y0, top + start),
                           min(x1, left + inset + bounds[2]), min(y1, top + end)))
    return result


def wrap_to_bands(words, bands):
    """Allocate recognized words by estimated character capacity of each line."""
    weights = [(right-left)/(bottom-top) for left, top, right, bottom in bands]
    lengths = [0]
    for word in words:
        lengths.append(lengths[-1] + len(word) + 1)
    rows = []
    start = 0
    for index, weight in enumerate(weights[:-1]):
        target = (lengths[-1] - lengths[start]) * weight / sum(weights[index:])
        limit = len(words) - (len(bands) - index - 1)
        end = min(range(start + 1, limit + 1),
                  key=lambda stop: abs(lengths[stop] - lengths[start] - target))
        rows.append(words[start:end])
        start = end
    rows.append(words[start:])
    return rows


def corroborated_line(entries):
    """Use raster word rectangles and the fitted baseline, not its text."""
    words, boxes = zip(*entries)
    left, top = min(box[0] for box in boxes), min(box[1] for box in boxes)
    right, bottom = max(box[2] for box in boxes), max(box[3] for box in boxes)
    child = [OcrElement(ocr_class=OcrClass.WORD, bbox=BoundingBox(*box), text=word)
             for word, box in entries]
    baseline = None
    if len(boxes) >= 3:
        centers = [(box[0] + box[2]) / 2 for box in boxes]
        if len(set(centers)) > 1:
            bases = [box[3] - 0.2 * (box[3] - box[1]) for box in boxes]
            slope, offset = statistics.linear_regression(centers, bases)
            if abs(slope) <= 0.2:
                baseline = Baseline(slope=slope, intercept=slope * left + offset - bottom)
    return OcrElement(ocr_class=OcrClass.LINE, bbox=BoundingBox(left, top, right, bottom),
                      baseline=baseline, children=child), " ".join(words)


def region_lines(regions, width, height, image=None, *, image_path=None):
    """Convert region boxes into ordered OCR line/word trees."""
    lines = []
    transcript = []
    observed = None
    pending = []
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
        words_flat = [word for row in rows for word in row]
        bands = raster_lines(image, (x0, y0, x1, y1)) if image is not None else []
        pending.append(((x0, y0, x1, y1), rows, words_flat, bands))
        if image_path is not None and observed is None and len(rows) == 1 and len(words_flat) >= 6 and bands:
            heights = [bottom - top for _, top, _, bottom in bands]
            if max(heights) >= (x1 - x0) * 0.07 or max(heights) > 1.8 * statistics.median(heights):
                observed = line_geometry.page_words(image_path, (width, height))

    for (x0, y0, x1, y1), rows, words_flat, bands in pending:
        if observed and len(rows) == 1 and len(words_flat) >= 4:
            matched = line_geometry.match_region((x0, y0, x1, y1), words_flat, observed, max(len(bands), len(rows)))
            if matched:
                for entries in matched:
                    line, text = corroborated_line(entries)
                    lines.append(line)
                    transcript.append(text)
                continue
        if len(rows) <= len(bands) <= len(words_flat):
            if len(bands) > len(rows):
                rows = wrap_to_bands(words_flat, bands)
        else:
            # Preserve explicit model line breaks when raster evidence is unavailable.
            step = (y1-y0)/len(rows)
            bands = [(x0, y0+i*step, x1, y0+(i+1)*step)
                     for i in range(len(rows))]
        for words, (line_left, top, line_right, bottom) in zip(rows, bands):
            total = sum(len(word) for word in words) + len(words)-1
            scale = (line_right-line_left)/total
            offset = 0
            children = []
            for word in words:
                left = line_left+offset*scale
                right = line_left+(offset+len(word))*scale
                children.append(OcrElement(ocr_class=OcrClass.WORD,
                    bbox=BoundingBox(left, top, right, bottom), text=word))
                offset += len(word)+1
            lines.append(OcrElement(ocr_class=OcrClass.LINE,
                bbox=BoundingBox(line_left, top, line_right, bottom), children=children))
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
            grayscale = image.convert("L")
        model = os.environ.get("PDF_MAGIC_AI_EXTRACT_MODEL", review.PADDLEOCR_MODEL)
        regions = (paddle_regions(input_file) if model == review.PADDLEOCR_MODEL
                   else ollama_regions(input_file, model, width, height))
        lines, text = region_lines(regions, width, height, grayscale, image_path=input_file)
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
