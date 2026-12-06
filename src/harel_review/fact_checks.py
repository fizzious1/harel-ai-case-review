"""Validate verifiable facts against source labels and the reader's own citations."""

import re
from itertools import combinations

from .document_input import ICD_CODE, LUNG_CATEGORY, SUV, dimension_mm, iso_date
from .measurements import applicable_correction
from .source_checks import (
    canonical,
    name_parts,
    procedure_key,
    same_patient_name,
    supported_procedure,
)

IDENTITY = {"name", "mrn", "date_of_birth", "case_id"}
CODE_LISTS = {"cpt_codes", "diagnoses"}
CLINICAL = {"lung_rads", "suv_max", "nodule_size"}


LOBES = {
    "RUL": "right upper lobe",
    "RML": "right middle lobe",
    "RLL": "right lower lobe",
    "LUL": "left upper lobe",
    "LLL": "left lower lobe",
}


def target_consistent_refs(refs, target, passages):
    if target not in LOBES:
        return refs
    result = []
    for ref in refs:
        text = passages.get(ref, "")
        locations = {
            code
            for code, full in LOBES.items()
            if re.search(r"\b(?:" + code + "|" + full + r")\b", text, re.IGNORECASE)
        }
        if not locations or target in locations:
            result.append(ref)
    return result


def cited_clinical_value(field, value, prose):
    if field == "nodule_size":
        measured = list(dimension_mm(prose))
        if measured:
            return fact_key(field, value) in measured
        # Some reports contain only one diameter. Bind the number AND its unit.
        single = r"(?<![\w.])(\d+(?:\.\d+)?)\s*(mm|cm)\b"

        def single_mm(m):
            return float(m[1]) * (10 if m[2].lower() == "cm" else 1)

        if m := re.fullmatch(single, str(value).strip(), re.IGNORECASE):
            return any(
                abs(single_mm(m) - single_mm(other)) < 1e-8
                for other in re.finditer(single, prose, re.IGNORECASE)
            )
        return False
    pattern = LUNG_CATEGORY if field == "lung_rads" else SUV
    for match in re.finditer(pattern, prose, re.IGNORECASE):
        documented = match[1] if field == "lung_rads" else float(match[1])
        if fact_equivalent(field, value, documented):
            return True
    return False


def fact_key(field, value):
    if field in CODE_LISTS:
        return sorted({str(x).strip().upper() for x in value or []})
    if value is None:
        return None
    if field == "lung_rads":
        text = re.sub(
            r"^\s*(?:lung[- ]?rads\s*)?(?:category\s*)?[:=]?\s*",
            "",
            str(value),
            flags=re.IGNORECASE,
        )
        match = re.fullmatch(r"([0-4](?:[ABCX])?)(?:\s*\([^()]*\))?\s*", text, re.IGNORECASE)
        return match[1].upper() if match else text.strip().upper()
    if field == "nodule_size":
        # The published summary may give component lengths after the overall size.
        return next(dimension_mm(str(value)), " ".join(str(value).casefold().split()))
    if field == "requested_date":
        return iso_date(str(value)) or value
    if field in ("physician", "facility"):
        words = re.findall(r"[^\W_]+", str(value).casefold())
        if field == "physician":
            if words[:1] == ["dr"]:
                words = words[1:]
            if words[-1:] in (["md"], ["do"]):
                words = words[:-1]
        return " ".join(words)
    return canonical(field, value)


def fact_equivalent(field, a, b):
    if field == "name":
        return same_patient_name(a, b) if a and b else not a and not b
    return fact_key(field, a) == fact_key(field, b)


def source_fact_checks(reading, passages, labels, roles, changes=None):
    """Return repairable extraction errors, immutable source conflicts and check traces."""
    facts = reading["facts"]
    issues, checks = [], []

    def record(field, status, expected, observed, refs, reason, kind=None):
        refs = list(dict.fromkeys(refs))
        checks.append(
            {
                "field": field,
                "status": status,
                "expected": expected,
                "observed": observed,
                "refs": refs,
                "reason": reason,
            }
        )
        if kind:
            issues.append({"field": field, "kind": kind, "refs": refs, "reason": reason})

    for field in ("name", "date_of_birth", "procedure", "cpt_codes", "tissue_recommendation"):
        entry = facts[field]
        if not entry["value"]:
            record(
                field,
                "failed",
                "required fact",
                entry["value"],
                entry["refs"],
                f"Missing required {field}.",
                "repairable",
            )

    coagulation = facts["coagulation_status"]
    if coagulation["value"] in ("Normal", "Abnormal") and not any(
        roles.get(ref) == "lab" for ref in coagulation["refs"]
    ):
        record(
            "coagulation_status",
            "failed",
            "laboratory citation",
            coagulation["value"],
            coagulation["refs"],
            "Coagulation status needs a citation to the laboratory report.",
            "repairable",
        )

    for field in ("procedure", "cpt_codes"):
        item = facts[field]
        if not any(roles.get(r) == "request" for r in item["refs"]):
            record(
                field,
                "failed",
                "request-form citation",
                item["value"],
                item["refs"],
                f"{field} lacks a reference to the request form.",
                "repairable",
            )

    # An explicitly labeled fact cannot be replaced by a plausible uncited answer.
    for field in sorted(IDENTITY | {"cpt_codes"}):
        item = facts[field]
        if item["value"] and not labels.get(field):
            record(
                field,
                "failed",
                "documented label",
                item["value"],
                item["refs"],
                f"Documented {field} could not be independently verified from its source label.",
                "repairable",
            )

    target = reading.get("signals", {}).get("imaged_lobe", {}).get("value")
    for field, matches in labels.items():
        item = facts[field]
        value, cited = item["value"], set(item["refs"])
        if field in ("suv_max", "nodule_size"):
            matches = {
                v: relevant
                for v, refs in matches.items()
                if (relevant := target_consistent_refs(refs, target, passages))
            }
        if not matches:
            if field == "diagnoses" and value:
                documented = {
                    code.upper()
                    for ref in cited
                    if roles.get(ref) == "request"
                    for code in re.findall(ICD_CODE, passages[ref], re.IGNORECASE)
                }
                supported = set(value).issubset(documented)
                record(
                    field,
                    "matched" if supported else "failed",
                    sorted(documented),
                    value,
                    item["refs"],
                    "Diagnosis codes appear in the cited request."
                    if supported
                    else "Cite request passages containing each diagnosis code.",
                    None if supported else "repairable",
                )
                continue
            if field in CLINICAL and value is not None:
                source_refs = [
                    ref for ref in cited if roles.get(ref) in ("imaging", "consult", "request")
                ]
                if field in ("suv_max", "nodule_size"):
                    source_refs = target_consistent_refs(source_refs, target, passages)
                valid = any(
                    cited_clinical_value(field, value, passages[ref]) for ref in source_refs
                )
                record(
                    field,
                    "matched" if valid else "failed",
                    "compatible measurement or category in cited text",
                    value,
                    item["refs"],
                    "Value appears in the cited clinical source."
                    if valid
                    else f"Reported {field} lacks a matching value in its cited clinical source.",
                    None if valid else "repairable",
                )
                continue
            record(
                field,
                "unavailable",
                None,
                value,
                item["refs"],
                "No unambiguous source label was extracted for this field.",
            )
            continue
        expected = list(matches)
        all_refs = [r for group in matches.values() for r in group]
        refs = [*all_refs, *item["refs"]]
        if field == "name":
            if any(not same_patient_name(left, right) for left, right in combinations(expected, 2)):
                record(
                    field,
                    "source_conflict",
                    expected,
                    value,
                    refs,
                    "Labeled name values disagree between source records.",
                    "material",
                )
                continue
            compatible = all(same_patient_name(value, name) for name in expected)
            cited_match = bool(cited.intersection(all_refs))
        elif field in CODE_LISTS:
            compatible = fact_equivalent(field, value, expected)
            cited_match = all(cited.intersection(source) for source in matches.values())
        elif field == "procedure":
            # The requested service field may include an explicit target after "of".
            answer = procedure_key(value or "")
            matching = [
                source
                for text, source in matches.items()
                if answer
                and (
                    (documented := procedure_key(text)) == answer
                    or documented.startswith(answer + " of ")
                )
            ]
            compatible = bool(matching) and len(matching) == len(matches)
            cited_match = any(cited.intersection(source) for source in matching)
        else:
            correction = applicable_correction(field, matches, changes or [])
            if correction:
                compatible = value == correction.current
                cited_match = correction.current_ref in cited
                expected = [correction.current]
            else:
                if field in CLINICAL and len(expected) > 1:
                    # Multiple lesions or serial measurements can legitimately differ.
                    # A factual claim may use only the values supported by its citations;
                    # the readers must resolve which patient, time and lesion they refer to.
                    scoped = [k for k, source in matches.items() if cited.intersection(source)]
                    matching = [k for k in scoped if fact_equivalent(field, value, k)]
                    compatible = bool(matching) if value is not None else False
                    cited_match = bool(matching)
                    if not value and field in CLINICAL:
                        record(
                            field,
                            "needs_interpretation",
                            expected,
                            value,
                            refs,
                            "Several candidate source values require target or time-point interpretation.",
                        )
                        continue
                else:
                    if any(
                        not fact_equivalent(field, expected[0], candidate)
                        for candidate in expected[1:]
                    ):
                        record(
                            field,
                            "source_conflict",
                            expected,
                            value,
                            refs,
                            f"Labeled {field} values disagree or could not be reconciled.",
                            "material",
                        )
                        continue
                    compatible = fact_equivalent(field, value, expected[0])
                    cited_match = bool(cited.intersection(all_refs))
        if not compatible:
            reason = f"Labeled {field} values disagree or could not be reconciled."
            if field in CODE_LISTS:
                reason = f"The {field} list must match the bare codes documented on the request: {', '.join(expected)}."
            record(field, "failed", expected, value, refs, reason, "repairable")
        elif not cited_match:
            record(
                field,
                "failed",
                expected,
                value,
                refs,
                f"{field} is missing a citation to its documented source value.",
                "repairable",
            )
        else:
            record(field, "matched", expected, value, refs, "Value and source citation match.")

    service = facts["procedure"]
    value = procedure_key(service["value"] or "")
    if value and not supported_procedure(value):
        is_documented = any(
            value == procedure_key(source) for source in labels.get("procedure", {})
        )
        record(
            "procedure",
            "outside_scope",
            "robotic bronchoscopic lung sampling",
            service["value"],
            service["refs"],
            "The requested service is outside or unclear under this robotic lung-biopsy policy.",
            "material" if is_documented else "repairable",
        )
    if value and not labels.get("procedure"):
        cited_request = [r for r in service["refs"] if roles.get(r) == "request"]
        if not any(
            " " + value + " " in " " + procedure_key(passages[r]) + " " for r in cited_request
        ):
            record(
                "procedure",
                "failed",
                "verbatim service in cited request",
                service["value"],
                service["refs"],
                "Extracted procedure could not be verified in its cited records.",
                "repairable",
            )

    parts = reading.get("patient_name_parts")
    if parts:
        refs = parts["refs"]
        quote = " ".join((parts["verbatim"] or "").split())
        raw_refs = [r for r in refs if r in passages]
        exact = bool(quote) and any(quote in " ".join(passages[r].split()) for r in raw_refs)
        labels_cited = [
            name
            for name, indexes in labels.get("name", {}).items()
            if set(raw_refs).intersection(indexes)
        ]
        aligned = []
        for name in labels_cited:
            # Compare the whole labeled name to the reader's quoted name, accepting
            # surrounding label text only if it actually contains the exact full name.
            if not quote or not (name in quote or quote.rstrip(".") == name):
                continue
            family, comma, given = name.partition(",")
            given_middle = " ".join(filter(None, (parts["given"], parts["middle"])))
            full = " ".join(filter(None, (given_middle, parts["family"])))
            if comma:
                same_roles = name_parts(parts["family"]) == name_parts(family) and name_parts(
                    given_middle
                ) == name_parts(given)
            else:
                same_roles = name_parts(full) == name_parts(name)
            given_tokens = name_parts(given) if comma else name_parts(name)[:-1]
            if len(given_tokens) > 1 and len(given_tokens[-1]) == 1:
                same_roles = same_roles and name_parts(parts["middle"])[-1:] == given_tokens[-1:]
            if same_roles and same_patient_name(full, facts["name"]["value"]):
                aligned.append(name)
        valid = exact and bool(aligned)
        record(
            "patient_name_parts",
            "matched" if valid else "failed",
            labels_cited,
            parts,
            refs,
            "Name components agree with the cited complete labeled name."
            if valid
            else "Quote the complete labeled patient name exactly, cite its block and match given, middle and family components.",
            None if valid else "repairable",
        )
    return issues, checks
