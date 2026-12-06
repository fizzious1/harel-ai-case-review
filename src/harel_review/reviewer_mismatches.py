"""Describe recorded fact mismatches for display. Never recompute the recommendation."""

import re
from collections import defaultdict

FACT_REASONS = (
    re.compile(r"Labeled (?P<field>\w+) values disagree or could not be reconciled\."),
    re.compile(
        r"The (?P<field>diagnoses|cpt_codes) list must match the bare codes documented on the request: .+\."
    ),
    re.compile(r"Readers disagree on (?P<field>\w+)\."),
    re.compile(r"Readers disagree on (?P<field>coagulation status) \(.+\)\."),
)
FIELD_LABELS = {
    "diagnoses": "diagnosis codes",
    "cpt_codes": "CPT codes",
    "mrn": "medical record number",
    "fev1_percent": "FEV1 (% predicted)",
    "dlco_percent": "DLCO (% predicted)",
}


def recorded_field(reason, result):
    # Older published JSON has reason strings and refs, without a machine-readable field.
    for pattern in FACT_REASONS:
        match = pattern.fullmatch(reason["reason"])
        if match:
            field = match["field"].replace(" ", "_")
            if any(
                field in (result.get(role) or {}).get("facts", {})
                for role in ("primary", "verifier")
            ):
                return field
    return None


def source_marks(passages, terms):
    """Return exact character ranges in each cited passage, including punctuation and case as captured."""
    marks = {}
    for ref, candidates in terms.items():
        candidates = sorted({s for s in candidates if s}, key=len, reverse=True)
        if not candidates or ref not in passages:
            continue
        pattern = r"(?<!\w)(?:" + "|".join(map(re.escape, candidates)) + r")(?!\w)"
        spans = [m.span() for m in re.finditer(pattern, passages[ref], re.IGNORECASE)]
        if spans:
            marks[ref] = spans
    return marks


def code_formats(labels, readers, passages):
    """Align by documented code, never by list position. Retain each original reader string."""
    if not labels or len(readers) != 2:
        return None
    aligned = []
    for name, fact in readers:
        values = fact["value"]
        if not isinstance(values, list) or len(values) != len(labels):
            return None
        entries = {}
        for value in values:
            if not isinstance(value, str):
                return None
            match = re.fullmatch(r"([A-Za-z0-9.]+)(?:\s+[-–—]\s+(.+))?", value)
            if not match:
                return None
            code, description = match.groups()
            if code not in labels or code in entries:
                return None
            if description and not any(value in passages.get(ref, "") for ref in labels[code]):
                return None
            entries[code] = (value, description)
        aligned.append(entries)
    bare = [all(desc is None for _, desc in entries.values()) for entries in aligned]
    if bare[0] == bare[1]:
        return None
    detailed = 1 if bare[0] else 0
    if not all(desc for _, desc in aligned[detailed].values()):
        return None
    rows = []
    terms = defaultdict(list)
    for code, refs in labels.items():
        cells = [{"text": code, "refs": refs}]
        for entries in aligned:
            value, description = entries[code]
            cells.append({"text": value, "emphasis": description})
            if description:
                for ref in refs:
                    terms[ref].append(description)
        rows.append(cells)
    return rows, terms, detailed


def fact_comparison(field: str, result, refs):
    passages = result.get("passages", {})
    labels = {}
    cited = set(refs)
    for value, locations in result.get("labeled_values", {}).get(field, {}).items():
        locations = [r for r in locations if r in cited and r in passages]
        if locations:
            labels[str(value)] = locations
    readers = []
    for role, name in (("primary", "Primary reader"), ("verifier", "Independent verifier")):
        fact = (result.get(role) or {}).get("facts", {}).get(field)
        if fact:
            readers.append((name, fact))
    label = FIELD_LABELS.get(field, field.replace("_", " "))
    if field in ("diagnoses", "cpt_codes"):
        formatted = code_formats(labels, readers, passages)
        if formatted:
            rows, terms, detailed = formatted
            count = len(rows)
            codes = label.removesuffix("s") if count == 1 else label
            return {
                "detail": (
                    f"Both readers listed the same {count} {codes} found in the source. "
                    f"The {readers[detailed][0].lower()} included the descriptions. "
                    f"The {readers[1 - detailed][0].lower()} recorded the codes alone."
                ),
                "columns": ["Indexed code", *(name for name, _ in readers)],
                "rows": rows,
                "highlights": source_marks(passages, terms),
            }
    # Preserve missing, extra, ambiguous and genuinely different values without guessing a pairing.
    rows = []
    terms = defaultdict(list)
    for value, locations in labels.items():
        rows.append([{"text": "Indexed source"}, {"text": value, "refs": locations}])
        for ref in locations:
            terms[ref].append(value)
    for name, fact in readers:
        values = fact["value"] if isinstance(fact["value"], list) else [fact["value"]]
        values = [str(v) for v in values if v is not None and v != ""]
        locations = [r for r in fact.get("refs", []) if r in cited]
        rows.append(
            [{"text": name}, {"text": "\n".join(values) or "No value recorded", "refs": locations}]
        )
        for ref in locations:
            terms[ref].extend(values)
    return {
        "detail": f"Compare the entries for {label} with the cited source passages.",
        "columns": ["Compared entries", "Recorded value"],
        "rows": rows,
        "highlights": source_marks(passages, terms),
    }
