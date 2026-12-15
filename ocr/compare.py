"""Compare two OCR outputs against a manually transcribed reference."""
import argparse
import json
from pathlib import Path


def word_errors(reference, observed):
    """Levenshtein word edits; whitespace is ignored, spelling is not."""
    previous = list(range(len(observed) + 1))
    for i, word in enumerate(reference, 1):
        current = [i]
        for j, other in enumerate(observed, 1):
            current.append(min(current[-1] + 1, previous[j] + 1,
                               previous[j - 1] + (word != other)))
        previous = current
    return previous[-1]


def compare(reference, baseline, candidate):
    words = reference.split()
    if not words:
        raise ValueError("reference transcription is empty")
    result = {"reference_words": len(words)}
    for label, text in (("baseline", baseline), ("candidate", candidate)):
        errors = word_errors(words, text.split())
        result[label] = {"word_errors": errors, "word_error_rate": errors / len(words)}
    result["word_errors_avoided"] = result["baseline"]["word_errors"] - result["candidate"]["word_errors"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("reference", "baseline", "candidate"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(*(getattr(args, name).read_text(encoding="utf-8")
                               for name in ("reference", "baseline", "candidate"))), indent=2))


if __name__ == "__main__":
    main()
