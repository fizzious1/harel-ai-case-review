"""Recognize explicit corrections of like-for-like pulmonary measurements."""

import re
from dataclasses import dataclass

TESTS = {
    "fev1_percent": r"(?:pre[- ]bronchodilator|pre[- ]bd) FEV1",
    "dlco_percent": r"DLCO",
}
AMOUNT = r"(\d+(?:\.\d+)?)\s*%\s*predicted"
CURRENT = r"(?:current|corrected|final)(?: result)?\s*[:\-]?\s*"
OLD = r"(?:(?:previous(?:ly)?\s+)?superseded|withdrawn in error|reported in error)(?: result)?\s*[:\-]?\s*"


@dataclass(frozen=True)
class Correction:
    field: str
    previous: float
    current: float
    previous_ref: str
    current_ref: str


def corrections(passages, roles):
    """Require an affirmative correction in the same pulmonary test report."""
    found = []
    for ref, prose in passages.items():
        if roles.get(ref) != "pft":
            continue
        page, index = ref.rsplit(":", 1)
        text = prose.strip().rstrip(".").strip()
        for field, test in TESTS.items():
            measured = test + r"\s*:?\s*" + AMOUNT
            # One explicit subject, two values, both expressed in percent predicted.
            update = re.fullmatch(
                test + r"\s*(?::\s*|\s+)(?:was )?corrected from\s+" + AMOUNT + r"\s+to\s+" + AMOUNT,
                text,
                re.IGNORECASE,
            )
            if update:
                found.append(Correction(field, float(update[1]), float(update[2]), ref, ref))
                continue
            update = re.fullmatch(
                CURRENT
                + measured
                + r"\s*[,;]?\s+(?:replaces|replacing|supersedes)\s+"
                + r"(?:the )?(?:previous(?:ly reported)? )?(?:"
                + test
                + r"\s*:?\s*)?"
                + AMOUNT,
                text,
                re.IGNORECASE,
            )
            if update:
                found.append(Correction(field, float(update[2]), float(update[1]), ref, ref))
                continue
            old = re.fullmatch(OLD + measured, text, re.IGNORECASE)
            if not old:
                continue
            # A standalone current and superseded entry must be adjacent on one page.
            for offset in (-1, 1):
                other = f"{page}:{int(index) + offset}"
                current_text = passages.get(other, "").strip().rstrip(".").strip()
                current = re.fullmatch(CURRENT + measured, current_text, re.IGNORECASE)
                if current and roles.get(other) == "pft":
                    found.append(Correction(field, float(old[1]), float(current[1]), ref, other))
    return found


def applicable_correction(field, matches, candidates):
    entries = [c for c in candidates if c.field == field]
    if len(entries) != 1:
        return None
    c = entries[0]
    if c.previous == c.current or set(matches) != {c.previous, c.current}:
        return None
    # An independent occurrence of the old value can still be a competing result.
    if set(matches[c.previous]) != {c.previous_ref}:
        return None
    return c
