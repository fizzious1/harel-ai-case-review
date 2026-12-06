"""Conservative provenance checks for the five report types used in this task."""

import re
from collections import defaultdict

# Classify the *heading*, never the filename or a mention in the body of another report.
ROLE_HEADINGS = {
    "request": r"\b(?:prior auth(?:orization)? request|request form|authorization request)\b",
    "imaging": r"\b(?:diagnostic imaging report|chest ct|ct (?:chest|report)|computed tomography|radiology report)\b",
    "consult": r"\b(?:pulmonary consultation|pulmonology (?:note|consultation)|clinical notes?|consultation note|history (?:and|&) physical)\b",
    "lab": r"\b(?:laboratory report|lab(?:oratory)? results|clinical laboratories|hematology report)\b",
    "pft": r"\b(?:pulmonary function|spirometry report|pft report)\b",
}
CRITERION_ROLES = {
    "suspicious_nodule": ({"imaging"},),
    "tissue_sampling": ({"consult", "imaging"},),
    "procedure_fit": ({"consult", "request"},),
    "preliminary_tests": ({"lab"}, {"pft"}),
}
# These expressions establish topic relevance only. Interpretation, chronology,
# negation and clinical significance are evaluated by the two independent readers.
QUOTE_TOPIC = {
    "suspicious_nodule": r"suspici|malignan|spiculat|lung[- ]?rads|interval growth|irregular margin",
    "tissue_sampling": r"biops|tissue|histopatholog|sampl(?:e|ing)",
    "procedure_fit": r"\broute\b|approach|preferred over|accessib|airway|reachab|pathway|pneumothorax|catheter|navigation|navigable|bronchus|channel|angulation",
    "preliminary_tests": r"coagulat|hematolog|haematolog|metabolic|hematology|\blab(?:s|oratory)?\b|\bcbc\b|\binr\b|\bfev1\b|\bdlco\b|respiratory reserve|tolerat|normal limits|reference interval|satisfactor|pulmonary function",
}


def document_roles(passages):
    by_page = defaultdict(list)
    for ref, text in passages.items():
        by_page[ref.rsplit(":", 1)[0]].append((ref, text))
    roles = {}
    last_role = {}
    for page, items in by_page.items():
        document = page.rsplit("#", 1)[0]
        opening = " ".join(text for _, text in items)[:700]
        heading = re.split(
            r"\b(?:synthetic (?:clinical )?record|patient\s*:|beneficiary name\s*:|MRN\s*:|findings\s*:|impression\s*:)",
            opening,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0][:350]
        matches = [
            role
            for role, pattern in ROLE_HEADINGS.items()
            if re.search(pattern, heading, re.IGNORECASE)
        ]
        if matches:
            last_role[document] = matches[0] if len(matches) == 1 else None
        role = last_role.get(document)
        if role:
            roles.update((ref, role) for ref, _ in items)
    return roles


QUOTE_FINDING = {
    "tissue_sampling": r"recommend|endors|warrant|indicat|calls? for|advis|adopt|plan|require|proceed|obtain|need|order|favor",
    "procedure_fit": r"prefer|access|lower|suitab|adequate|optimal|favor|reach|fits?\b|support|open|reduc|navig|feasible|less risk|saf",
    "preliminary_tests": r"satisfactor|acceptable|normal|tolerat|clear|adequate|suitable|reserve|no (?:evidence|contraindication|restriction)|\d+(?:\.\d+)?\s*(?:%|seconds?|g/dl)",
}
TEST_FINDING = {
    "lab": r"coagulat|panel|hematolog|haematolog|hematology|metabolic|\bcbc\b|\binr\b|blood count|laboratory test|patient results|all values|patient.*sample",
    "pft": r"tolerat|reserve|pulmonary function standpoint|\bfev1\b|\bdlco\b|bronchoscopic procedure|pulmonary risk",
}


def criterion_provenance(field, assessment, passages, roles, *, structured=False):
    refs = assessment["refs"]
    expected = CRITERION_ROLES[field]
    cited_roles = {roles.get(ref) for ref in refs}
    failures = []
    for choices in expected:
        if not choices & cited_roles:
            failures.append(f"{field} lacks cited {' or '.join(sorted(choices))} evidence.")
        elif not structured and field == "preliminary_tests":
            role = next(iter(choices))
            if not any(
                roles.get(ref) == role
                and re.search(TEST_FINDING[role], passages[ref], re.IGNORECASE)
                for ref in refs
                if ref in passages
            ):
                failures.append(f"preliminary_tests lacks a cited {role} finding.")
    quote = assessment["quote"]
    matched = [ref for ref in refs if quote.strip() and quote in passages.get(ref, "")]
    if not matched:
        failures.append(f"{field} lacks a verified source quotation.")
    elif not any(roles.get(ref) in set.union(*expected) for ref in matched):
        if not failures:
            failures.append(f"{field} quotation comes from an unsuitable or unrecognized source.")
    elif not structured and (
        len(re.findall(r"\w+", quote)) < 2
        or not re.search(QUOTE_TOPIC[field], quote, re.IGNORECASE)
        or (field in QUOTE_FINDING and not re.search(QUOTE_FINDING[field], quote, re.IGNORECASE))
    ):
        failures.append(f"{field} quotation does not identify a criterion-specific finding.")
    return failures


def name_parts(value):
    """Normalize explicit patient names, including 'family, given middle' headings."""
    if not value:
        return ()
    family, comma, given = value.partition(",")
    ordered = given + " " + family if comma else value
    return tuple(re.findall(r"[^\W\d_]+", ordered.casefold()))


def same_patient_name(left, right):
    a, b = name_parts(left), name_parts(right)
    if len(a) < 2 or len(b) < 2 or a[0] != b[0] or a[-1] != b[-1]:
        return False
    # An omitted middle name or a matching middle initial is compatible.
    for x, y in zip(a[1:-1], b[1:-1]):
        if x != y and not (min(len(x), len(y)) == 1 and x[0] == y[0]):
            return False
    return True


def supported_procedure(value):
    """The provided policy is for robot-assisted bronchoscopic lung sampling."""
    return (
        bool(re.search(r"\brobot(?:ic(?:ally)?| assisted)\b", value))
        and bool(re.search(r"\b(?:transbronchial|bronchoscop\w*|endobronchial)\b", value))
        and bool(re.search(r"\b(?:biops\w*|sampl\w*|tissue (?:acquisition|diagnosis))\b", value))
    )


def procedure_key(value: str) -> str:
    words = " ".join(re.findall(r"[^\W_]+", value.casefold()))
    words = re.sub(r"\brobotic assisted\b", "robotic", words)
    return words.replace("transbronchial lung biopsy", "transbronchial biopsy")


def canonical(field, value):
    if field == "cpt_codes":
        return frozenset(str(code).strip().upper() for code in (value or []))
    if not isinstance(value, str):
        return value
    if field == "procedure":
        return procedure_key(value)
    if field == "name":
        value = " ".join(re.findall(r"[^\W_]+", value.casefold()))
    return value.strip().casefold()
