"""Independent raster OCR word scores; never substitute model confidence for OCR scores."""

from collections import defaultdict
import csv
import io
import subprocess

from ocr.spelling import WORD


def parse_tsv(tsv: str) -> list[tuple[str, float | None]]:
    """Read Tesseract word rows. Split compounds have no individual score."""
    words = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t"):
        if row.get("level") != "5":
            continue
        matches = WORD.findall(row.get("text") or "")
        try:
            score = float(row["conf"]) / 100
            score = score if 0 <= score <= 1 else None
        except (KeyError, ValueError, TypeError):
            score = None
        words.extend((word, score if len(matches) == 1 else None) for word in matches)
    return words


def raster_words(image_path):
    """Return actual recognizer scores, or a diagnostic if unavailable."""
    try:
        result = subprocess.run(
            ["tesseract", str(image_path), "stdout", "-l", "eng", "tsv"],
            capture_output=True, text=True, check=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return [], f"unavailable: {type(error).__name__}"
    words = parse_tsv(result.stdout)
    return words, "ok" if words else "no-words"


def contexts(words):
    """Index unique two-sided contexts; never guess across ambiguous repeats."""
    index = defaultdict(list)
    for i in range(1, len(words) - 1):
        key = (words[i - 1].casefold(), words[i + 1].casefold())
        index[key].append(i)
    return index


def attach_word_evidence(blocks, observed, specialist_text):
    """Attach an independent observation (or null) to each source word.

    A score describes the raster recognizer's observed word, not the original
    PDF's OCR token or a calibrated probability. Require unique neighbors on
    both sides in the source and in each comparison stream.
    """
    source = [(block, match) for block in blocks for match in WORD.finditer(str(block["text"]))]
    source_words = [match.group() for _, match in source]
    raster = [word for word, _ in observed]
    specialist = WORD.findall(specialist_text)
    a, b, c = map(contexts, (source_words, raster, specialist))
    for block in blocks:
        block["word_ocr"] = []
    for i, (block, match) in enumerate(source):
        entry = {"offset": match.start(), "source": match.group(),
                 "observed": None, "confidence": None, "specialist": None}
        if 0 < i < len(source) - 1:
            key = (source_words[i - 1].casefold(), source_words[i + 1].casefold())
            if len(a[key]) == 1:
                if len(b[key]) == 1:
                    entry["observed"], entry["confidence"] = observed[b[key][0]]
                if len(c[key]) == 1:
                    entry["specialist"] = specialist[c[key][0]]
        block["word_ocr"].append(entry)
