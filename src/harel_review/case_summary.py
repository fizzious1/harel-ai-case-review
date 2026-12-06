"""Add source-supported detail to the published summary without altering model records."""

import re
from collections import defaultdict
from datetime import datetime

from .source_checks import name_parts


def _age_observations(passages, patient_name):
    """Compare a document's stated patient age with its own DOB and encounter date."""
    documents = defaultdict(dict)
    for ref, text in passages.items():
        documents[ref.rsplit("#", 1)[0]][ref] = text

    checks = []
    surname = ""
    if patient_name:
        family, comma, _ = patient_name.partition(",")
        surname = re.escape(family.strip() if comma else patient_name.split()[-1])
    history = r"Chief Complaint:|Clinical History:|Patient is a"
    if surname:
        history += rf"|{surname} is a"
    date_token = r"([A-Za-z]+ \d{1,2}, \d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})"
    for parts in documents.values():
        dates = {"birth": {}, "encounter": {}}
        ages = {}
        for ref, text in parts.items():
            for name, label in (
                ("birth", r"\b(?:DOB|Date of Birth)"),
                ("encounter", r"(?:\bDate Submitted|\bTest Date|\bExam Date|(?<!Requested )\bDOS)"),
            ):
                for match in re.finditer(label + r"\s*:\s*" + date_token, text, re.IGNORECASE):
                    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%B %d, %Y"):
                        try:
                            date = datetime.strptime(match[1], fmt).date()
                        except ValueError:
                            continue
                        dates[name].setdefault(date, ref)
                        break
            # Explicit patient demographics or the patient's history. Family ages,
            # historical ages and arbitrary numbers in results do not match.
            for match in re.finditer(
                r"\bDOB\s*:\s*[^()]{1,22}\(Age:\s*(\d{1,3})\)|"
                rf"(?:{history})\s*(\d{{1,3}})-year-old (?:female|male|patient)\b",
                text,
                re.IGNORECASE,
            ):
                ages.setdefault(int(match[1] or match[2]), ref)
        if len(dates["birth"]) != 1 or len(dates["encounter"]) != 1 or len(ages) != 1:
            continue
        dob, dob_ref = next(iter(dates["birth"].items()))
        visit, visit_ref = next(iter(dates["encounter"].items()))
        age, age_ref = next(iter(ages.items()))
        calculated = visit.year - dob.year - ((visit.month, visit.day) < (dob.month, dob.day))
        if 0 <= calculated <= 125:
            checks.append((dob, age, calculated, [age_ref, dob_ref, visit_ref]))
    notes = []
    for dob, age, calculated in sorted({c[:3] for c in checks if c[1] != c[2]}):
        relevant = [
            c for c in checks if c[0] == dob and c[2] == calculated and c[1] in (age, calculated)
        ]
        detail = f"Recorded age {age} differs from age {calculated} calculated from the documented birth and encounter dates."
        if any(c[1] == calculated for c in relevant):
            detail += f" Another record explicitly gives age {calculated}."
        notes.append(
            {
                "kind": "calculated_age_check",
                "detail": detail,
                "refs": list(dict.fromkeys(r for c in relevant for r in c[3])),
            }
        )
    return notes


def enrich_findings(report):
    """Publish cited PET wording shared by both readers and note documented age discrepancies."""
    passages = report["passages"]
    if report["recommendation"]["status"] == "APPROVE":
        parts = report["primary"].get("patient_name_parts") or {}
        given_first = " ".join(
            parts[key] for key in ("given", "middle", "family") if parts.get(key)
        )
        current = report["patient"]["name"]
        if (
            given_first
            and current
            and "," in current
            and name_parts(current) == name_parts(given_first)
        ):
            verifier = report["verifier"]
            reviewed = verifier["facts"]["name"] if verifier else None
            if (
                reviewed
                and reviewed["value"]
                and "," not in reviewed["value"]
                and name_parts(reviewed["value"]) == name_parts(given_first)
            ):
                given_first = reviewed["value"]
                report["evidence"]["name"] = list(
                    dict.fromkeys(report["evidence"]["name"] + reviewed["refs"])
                )
            report["patient"]["name"] = given_first
    report["observations"] = _age_observations(passages, report["patient"]["name"])
    verifier = report["verifier"]
    if not verifier or report["recommendation"]["status"] != "APPROVE":
        return
    primary_refs = report["primary"]["facts"]["pet_ct"]["refs"]
    verifier_refs = verifier["facts"]["pet_ct"]["refs"]
    suv = report["clinical_summary"]["suv_max"]
    if not isinstance(suv, (int, float)) or suv != verifier["facts"]["suv_max"]["value"]:
        return
    # Prefer a complete PET section cited by both readers. One layout block can
    # contain the nodule, uptake and extent together.
    for anchor in primary_refs:
        text = passages.get(anchor, "")
        measured = re.search(r"\bSUVmax(?:\s+of)?\s*[:=]?\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if (
            anchor not in verifier_refs
            or not re.match(r"PET[- ]CT\b", text, re.IGNORECASE)
            or not re.search(r"\b(?:FDG-avid|FDG uptake)\b", text, re.IGNORECASE)
            or not measured
            or float(measured[1]) != suv
        ):
            continue
        if re.search(
            r"\b(?:distant metasta|mediastinal|hilar|metastatic disease|nodal uptake)",
            text,
            re.IGNORECASE,
        ):
            report["clinical_summary"]["pet_ct"] = text
            report["evidence"]["pet_ct"] = [anchor]
            return
