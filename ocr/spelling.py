"""Conservatively retain source spellings when an AI proposes small word edits."""

from difflib import SequenceMatcher
import re


WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def spelling_distance(left: str, right: str) -> int:
    """Levenshtein distance, capped at three for this preservation policy."""
    if abs(len(left) - len(right)) > 2:
        return 3
    row = list(range(len(right) + 1))
    for i, char in enumerate(left, 1):
        following = [i]
        for j, other in enumerate(right, 1):
            following.append(min(following[-1] + 1, row[j] + 1, row[j - 1] + (char != other)))
        row = following
    return min(row[-1], 3)


def supported_repair(original, replacement, evidence, review_confidence):
    """Require a high-scoring, context-aligned raster word and specialist agreement."""
    if type(review_confidence) not in (float, int) or not 0.98 <= review_confidence <= 1:
        return False
    if not isinstance(evidence, list):
        return False
    matches = [item for item in evidence if isinstance(item, dict)
               and type(item.get("offset")) is int and item["offset"] == original.start()]
    if len(matches) != 1:
        return False
    item = matches[0]
    score = item.get("confidence")
    return (item.get("source") == original.group()
            and item.get("observed") == replacement.group()
            and item.get("specialist") == replacement.group()
            and type(score) in (int, float) and 0.95 <= score <= 1)


def preserve_source_spellings(source: str, proposed: str, word_evidence=None,
                              review_confidence=None) -> tuple[str, list[dict[str, str]]]:
    """Restore small spelling substitutions without trusting model confidence.

    Without independent, context-aligned recognition evidence, a near-spelling
    change cannot distinguish a genuine recognition error from a printed typo. Punctuation, case, hyphen joining, and larger repairs remain
    available to the reviewer.
    """
    original = list(WORD.finditer(source))
    reviewed = list(WORD.finditer(proposed))
    before = [word.group().casefold() for word in original]
    after = [word.group().casefold() for word in reviewed]
    edits = []
    for kind, start, end, new_start, new_end in SequenceMatcher(
        None, before, after, autojunk=False
    ).get_opcodes():
        if kind != "replace":
            continue
        # Match close spellings inside a changed run even when the model also
        # removes a scan mark or adds a missing word in that same run.
        used = set()
        for index in range(start, end):
            word = before[index]
            if len(word) < 3:
                continue
            limit = 1 if len(word) == 3 else 2
            candidates = []
            for other in range(new_start, new_end):
                if other in used or len(after[other]) < 3:
                    continue
                distance = spelling_distance(word, after[other])
                if 0 < distance <= limit:
                    candidates.append((distance, other))
            if not candidates:
                continue
            _, other = min(candidates)
            used.add(other)
            # The replacement must also occupy the same local context in the
            # proposed text; a matching word elsewhere is not corroboration.
            same_context = (0 < index < len(before) - 1 and 0 < other < len(after) - 1
                            and before[index - 1] == after[other - 1]
                            and before[index + 1] == after[other + 1])
            if same_context and supported_repair(
                original[index], reviewed[other], word_evidence, review_confidence
            ):
                continue
            edits.append((reviewed[other].start(), reviewed[other].end(), original[index].group(), reviewed[other].group()))
    result = proposed
    for start, end, replacement, _ in sorted(edits, reverse=True):
        result = result[:start] + replacement + result[end:]
    return result, [{"source": source, "proposed": target} for _, _, source, target in edits]
