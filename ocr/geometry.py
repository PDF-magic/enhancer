"""Optional Tesseract geometry corroboration; text always comes from AI OCR."""
import csv
from difflib import SequenceMatcher
import io
import re
import statistics
import subprocess
import unicodedata


def page_words(image_path, size):
    try:
        result = subprocess.run(
            ["tesseract", str(image_path), "stdout", "-l", "eng", "--psm", "3", "tsv"],
            capture_output=True, text=True, check=True, timeout=45,
        )
        words = []
        for row in csv.DictReader(io.StringIO(result.stdout), delimiter="\t"):
            if row["level"] != "5":
                continue
            token = key(row["text"])
            if not token:
                continue
            left, top, width, height = (int(row[field]) for field in ("left", "top", "width", "height"))
            confidence = float(row["conf"])
            if not (0 <= left < left + width <= size[0] and 0 <= top < top + height <= size[1]
                    and 0 <= confidence <= 100):
                continue
            line = tuple(int(row[field]) for field in ("block_num", "par_num", "line_num"))
            joins_next = row["text"].rstrip().endswith(("-", "‐", "\u00ad"))
            words.append((line, token, (left, top, left + width, top + height), confidence, joins_next))
        return words
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, csv.Error):
        return []


def key(token):
    return "".join(c for c in unicodedata.normalize("NFKC", token).casefold() if c.isalnum())


def interpolate(boxes, count):
    """Divide only the TSV extent between independently matched words."""
    if count == len(boxes):
        return boxes
    left = min(box[0] for box in boxes)
    right = max(box[2] for box in boxes)
    top = min(box[1] for box in boxes)
    bottom = max(box[3] for box in boxes)
    return [(left + (right - left) * i / count, top,
             left + (right - left) * (i + 1) / count, bottom) for i in range(count)]


def match_region(region, words, observed, minimum_lines):
    x0, y0, x1, y1 = region
    near = [entry for entry in observed
            if x0 <= (entry[2][0] + entry[2][2]) / 2 <= x1
            and y0 <= (entry[2][1] + entry[2][3]) / 2 <= y1]
    if len(near) < 4 or len(near) > 1.4 * len(words) or len(words) > 1.4 * len(near):
        return []
    if len({entry[0] for entry in near}) <= minimum_lines or statistics.median(e[3] for e in near) < 65:
        return []
    source_keys = list(map(key, words))
    match = SequenceMatcher(a=source_keys, b=[entry[1] for entry in near], autojunk=False)
    if match.ratio() < 0.76:
        return []
    opcodes = match.get_opcodes()
    anchors = {i + offset: a + offset for operation, i, j, a, _ in opcodes
               if operation == "equal" for offset in range(j - i)}
    rows = {}
    for operation, i, j, a, b in opcodes:
        if operation == "insert":  # no recognized source word for this apparent raster token
            continue
        if operation == "delete":
            # Keep an inline superscript only between exact neighboring words.
            # A terminal note can also be retained beside the final exact row.
            marker = "".join(words[i:j])
            terminal = j == len(words) and re.fullmatch(r"[*†‡§¶\d.$^{}()\[\]¹²³⁴⁵⁶⁷⁸⁹⁰]+", marker)
            inline_marker = re.fullmatch(r"\$\^\{[\d*†‡]+\}\$", marker)
            article = (j - i == 4 and words[j - 1].casefold() in {"a", "an", "the"}
                       and re.fullmatch(r"\$\^\{[\d*†‡]+\}\$", "".join(words[i:j - 1])))
            inline = (0 < a < len(near) and anchors.get(i - 1) == a - 1 and anchors.get(j) == a
                      and (inline_marker or article))
            if not 1 <= j - i <= 4 or not rows or not (terminal or inline):
                return []
            row = next(reversed(rows.values()))
            left, top, right, bottom = row[-1][1]
            end = min(x1, right + (bottom - top) * 0.65)
            if inline:
                previous, following = near[a - 1], near[a]
                if article and (previous[0] == following[0]
                                or previous[2][0] - following[2][0] < (x1 - x0) / 4):
                    return []
                if previous[0] == following[0]:
                    end = min(end, following[2][0])
                elif not (previous[2][1] < following[2][1] <= previous[2][3] + 2 * (bottom - top)):
                    return []
            start = right if end > right else right - min(3, right - left)
            end = max(end, right)
            for word, box in zip(words[i:j], interpolate([(start, top, end, bottom)], j - i)):
                row.append((word, box, False))
            continue
        evidence = near[a:b]
        row_keys = [entry[0] for entry in evidence]
        if j - i != b - a:
            if len(set(row_keys)) != 1:
                # A printed line-end hyphen can be absent from the AI token.
                # Keep the original word intact at its first printed segment.
                if (j - i != 1 or len(evidence) != 2 or not (0 < a < b < len(near))
                        or evidence[0][2][0] <= evidence[1][2][0]):
                    return []
                first, second = (entry[1] for entry in evidence)
                token = source_keys[i]
                marked_hyphen = len(evidence[0]) > 4 and evidence[0][4]
                if not marked_hyphen:
                    # A short corrupted prefix at a proven line break is
                    # usable only with a long exact suffix and both anchors.
                    if (len(first) > 3 or len(second) < max(6, 0.6 * len(token))
                            or not token.endswith(second) or anchors.get(i - 1) != a - 1 or anchors.get(j) != b
                            or near[a - 1][0] != evidence[0][0] or near[b][0] != evidence[1][0]
                            or evidence[0][2][0] - evidence[1][2][0] < (x1 - x0) / 4
                            or SequenceMatcher(a=token, b=first + second).ratio() < 2 / 3):
                        return []
                elif token == first + second:
                    if not (any(0 < a - anchors.get(k, a) <= 4 for k in range(i - 4, i))
                            and any(0 <= anchors.get(k, -1) - b < 4 for k in range(j, j + 4))):
                        return []
                elif (anchors.get(i - 1) != a - 1 or anchors.get(j) != b
                      or not (token.startswith(first) or token.endswith(second))
                      or SequenceMatcher(a=token, b=first + second).ratio() < 0.7):
                    return []
                evidence = evidence[:1]
            row_keys = row_keys[:1] * (j - i)
        for token, line, bbox in zip(words[i:j], row_keys, interpolate([e[2] for e in evidence], j - i)):
            group = rows.setdefault(line, [])
            group.append((token, bbox, operation == "equal"))
    if len(rows) <= minimum_lines or any(
        sum(e[2] for e in row) < max(1, (len(row) + 1) // 2) for row in rows.values()
    ):
        return []
    return [[(word, box) for word, box, _ in row] for row in rows.values()]
