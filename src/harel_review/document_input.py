"""Local intake for searchable PDFs. Readers return {filename#page: text} for indexing."""

import re
import struct
import zlib
from collections import defaultdict
from datetime import date, datetime

from pypdf import PdfReader
from pypdf.errors import DependencyError, PyPdfError

from .evidence import index_passages
from .measurements import corrections
from .source_checks import ROLE_HEADINGS, document_roles, name_parts


class InputNeedsReview(ValueError):
    """The available source pages cannot support a complete review."""

    def __init__(self, detail, inventory=None):
        super().__init__(detail)
        self.inventory = list(inventory or ())


# PDF parsing and text extraction can also raise built-in exceptions on unusual inputs.
PDF_INPUT_ERRORS = (
    PyPdfError,
    DependencyError,
    OSError,
    ValueError,
    LookupError,
    TypeError,
    AttributeError,
    AssertionError,
    ArithmeticError,
    NotImplementedError,
    RecursionError,
    struct.error,
    zlib.error,
)


def _read_attachment(path):
    entry = {
        "filename": path.name,
        "status": "unreadable",
        "detail": "",
        "page_count": None,
        "readable_pages": [],
        "page_issues": [],
    }
    pages = {}
    if path.suffix.lower() != ".pdf":
        entry.update(status="unsupported", detail="Unsupported attachment format.")
        return pages, entry

    try:
        with path.open("rb") as stream:
            reader = PdfReader(stream)
            entry["page_count"] = len(reader.pages)
            for number in range(1, entry["page_count"] + 1):
                try:
                    page = reader.pages[number - 1]
                    try:
                        text = page.extract_text(
                            extraction_mode="layout", layout_mode_strip_rotated=False
                        )
                    except PDF_INPUT_ERRORS:
                        text = ""
                    if not text.strip():
                        text = page.extract_text()
                    if text.strip():
                        pages[f"{path.name}#{number}"] = text
                        entry["readable_pages"].append(number)
                        continue
                    detail = "No searchable text."
                except PDF_INPUT_ERRORS as error:
                    detail = f"Text extraction failed ({type(error).__name__})."
                entry["page_issues"].append({"page": number, "detail": detail})
    except PDF_INPUT_ERRORS as error:
        entry["detail"] = f"Could not read this PDF ({type(error).__name__})."
        return pages, entry

    if not entry["page_count"]:
        entry["detail"] = "The PDF has zero pages."
    elif entry["page_issues"]:
        entry["status"] = "partial" if pages else "unreadable"
        entry["detail"] = "Some pages contain no usable searchable text."
    else:
        entry.update(status="readable", detail="All pages yielded searchable text.")
    return pages, entry


def attachment_problems(entry):
    name = entry["filename"]
    return [
        f"{name}, page {issue['page']}: {issue['detail']}" for issue in entry["page_issues"]
    ] or [f"{name}: {entry['detail']}"]


def _read_packet(folder):
    pages, inventory = {}, []
    for path in sorted(folder.iterdir()):
        if path.is_file() and not path.name.startswith("."):
            attached_pages, entry = _read_attachment(path)
            pages.update(attached_pages)
            inventory.append(entry)
    if not pages:
        detail = " ".join(problem for item in inventory for problem in attachment_problems(item))
        raise InputNeedsReview(detail or "No documents supplied.", inventory)
    return pages, inventory


def searchable_pdf_pages(folder):
    """Compatibility interface for readers returning {filename#physical_page: text}."""
    pages, _ = _read_packet(folder)
    return pages


def load_packet(folder, reader=searchable_pdf_pages):
    """Return cited passages and a disposition for every input attachment."""
    if reader is searchable_pdf_pages:
        pages, inventory = _read_packet(folder)
    else:
        pages = reader(folder)
        by_file = defaultdict(list)
        for key, text in pages.items():
            name, number = key.rsplit("#", 1)
            by_file[name].append((int(number), bool(text.strip())))
        inventory = []
        for name, items in sorted(by_file.items()):
            readable = [n for n, ok in items if ok]
            issues = [{"page": n, "detail": "No searchable text."} for n, ok in items if not ok]
            status = "readable" if not issues else ("partial" if readable else "unreadable")
            inventory.append(
                {
                    "filename": name,
                    "status": status,
                    "page_count": len(items),
                    "readable_pages": readable,
                    "page_issues": issues,
                    "detail": "Pages supplied by the configured reader.",
                }
            )
    passages = index_passages(pages)
    if not passages:
        detail = " ".join(problem for item in inventory for problem in attachment_problems(item))
        raise InputNeedsReview(detail or "No searchable source passages were available.", inventory)
    return passages, inventory


def load_passages(folder, reader=searchable_pdf_pages):
    """Return addressable text for callers that only need the extracted passages."""
    passages, _ = load_packet(folder, reader)
    return passages


def require_readable_clinical_pages(inventory, roles):
    """Block an incomplete required record, keeping surplus-file warnings separate."""
    known_files = {ref.rsplit("#", 1)[0] for ref in roles}
    missing_roles = ROLE_HEADINGS.keys() - set(roles.values())
    problems = []
    for entry in inventory:
        if entry["status"] not in {"partial", "unreadable"}:
            continue
        name = entry["filename"]
        if name not in known_files and not missing_roles:
            continue
        problems.extend(attachment_problems(entry))
    if problems:
        reason = "Required records could not be read in full."
        if missing_roles:
            reason += " Missing document types: " + ", ".join(sorted(missing_roles)) + "."
        raise InputNeedsReview(" ".join([reason, *problems]), inventory)


# Trust explicit demographic field boundaries, including a name split across
# display passages. An initial is part of the field until the next label.
NAME = (
    r"\b(?:patient(?: name)?|beneficiary name)\s*:\s*(.+?)"
    r"(?=\s*(?:[|;]|\b(?:DOB|date of birth|MRN|DOS|test date|exam date|date submitted|"
    r"accession(?: #)?|collection date|report date|ordering MD|gender|age)\s*[:#]|$))"
)
PATTERNS = {
    "mrn": r"\bMRN\s*:\s*([A-Za-z0-9-]+)\b",
    "date_of_birth": r"\b(?:DOB|date of birth)\s*:\s*(\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})\b",
    "case_id": r"\b(?:tracking\s*#|case id)\s*:\s*([A-Z0-9-]+)",
    "fev1_percent": r"\b(?:pre[- ]bronchodilator|pre[- ]bd) FEV1\s*:?\s*(\d+(?:\.\d+)?)\s*%\s*predicted",
    "dlco_percent": r"\bDLCO\s*:?\s*(\d+(?:\.\d+)?)\s*%\s*predicted",
}
CPT_HEADING = r"\bCPT(?:\s+Codes?|\s+Code\(s\))?(?:\(s\))?\s*:?\s*"
CPT_END = r"(?=\s*(?:\bICD[- ]?10|\bdiagnos(?:is|es)\b|\bplace of service|\bfacility\b|\brequested (?:DOS|date)|\bSECTION \d|[.;](?=\s|$)(?!\s*\d{4}[0-9FTU]\b)|$))"
CPT_TOKEN = r"[0-9]{4}[0-9FTU]"
CPT_CODE = rf"(?<![a-zA-Z0-9]){CPT_TOKEN}(?![a-zA-Z0-9])"
# A percentage has meaning only when both the pre/post header order and the
# units/column order of this supported spirometry table are unambiguous.
TABLE_HEADER = r"\bParameter\s+Pre[- ]BD\s+Pred\s+%\s*Pred\s+Post[- ]BD\s+%\s*Pred\s+%\s*Change\b"
FEV1_ROW = r"\bFEV1\s*\(L\)\s+\d+(?:\.\d+)?\s+\d+(?:\.\d+)?\s+(\d+(?:\.\d+)?)%\s+\d+(?:\.\d+)?\s+\d+(?:\.\d+)?%\s+[+-]?\d+(?:\.\d+)?%"


# In a form row, explicit adjacent labels delimit fields. Preserving whole PDF
# layout blocks also lets the end of a row delimit a stand-alone field.
FORM_FIELDS = {
    "procedure": r"(?:procedure/service|requested (?:service|procedure))",
    "physician": r"(?:provider name|(?:requesting )?physician)",
    "facility": r"facility",
    "requested_date": r"(?:requested DOS|date requested|requested date|date of service)",
    "diagnoses": r"(?:(?:ICD[- ]?10 )?diagnos(?:is|es)(?: codes?)?)",
}
FORM_BOUNDARY = (
    r"(?=\s*(?:[|;]|\b(?:CPT(?:\s+Codes?|\s+Code\(s\))?|ICD[- ]?10|"
    r"Diagnosis|Diagnoses|Date requested|Requested (?:DOS|date|service)|Physician|"
    r"Provider Name|Facility(?: NPI)?|Priority|Place of Service|Specialty|NPI|"
    r"Address|SECTION \d+|Patient|Provider|Order(?:ing)? (?:MD|provider)|"
    r"Date submitted|Chief complaint)\b|$))"
)
ICD_TOKEN = r"[A-Z][0-9][A-Z0-9](?:\.[A-Z0-9]{1,4})?"
ICD_CODE = rf"\b{ICD_TOKEN}\b"
LUNG_CATEGORY = r"\bLung[- ]?RADS(?:\s+(?:assessment|classification))?(?:\s*:?\s*category)?\s*[:=]?\s*([012345](?:[ABCX])?)\b"
SUV = r"\bSUV\s*[- ]?max(?:imum)?(?:\s+of)?\s*[:=]?\s*(\d+(?:\.\d+)?)\b"
DIMENSION = (
    r"(?<![\w.])(?P<a>\d+(?:\.\d+)?)\s*(?P<u1>mm|cm)?\s*(?:[x×]|by)\s*"
    r"(?P<b>\d+(?:\.\d+)?)\s*(?P<u2>mm|cm)?"
    r"(?:\s*(?:[x×]|by)\s*(?P<c>\d+(?:\.\d+)?)\s*(?P<u3>mm|cm)?)?(?!\w)"
)


def dimension_mm(text):
    """Canonical physical dimensions only when a unit is present."""
    for match in re.finditer(DIMENSION, text or "", re.IGNORECASE):
        unit = match["u3"] or match["u2"] or match["u1"]
        if unit:
            axes = [
                float(match[axis]) * (10 if (match[u] or unit).lower() == "cm" else 1)
                for axis, u in (("a", "u1"), ("b", "u2"), ("c", "u3"))
                if match[axis]
            ]
            yield " × ".join(f"{v:g}" for v in sorted(axes, reverse=True)) + " mm"


def iso_date(raw):
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(raw.strip().strip("."), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def overlapping_refs(offsets, start, end):
    return [ref for left, right, ref in offsets if left < end and start < right]


def labeled_values(passages):
    found = {
        field: {}
        for field in (
            "name",
            *PATTERNS,
            "cpt_codes",
            *FORM_FIELDS,
            "lung_rads",
            "suv_max",
            "nodule_size",
        )
    }
    roles = document_roles(passages)
    pages = defaultdict(list)

    def record(field, value, refs):
        existing = found[field].setdefault(value, [])
        existing.extend(ref for ref in refs if ref not in existing)

    for ref, prose in passages.items():
        # A billing list can continue onto another page of the same request.
        group = (
            (ref.rsplit("#", 1)[0], "request")
            if roles.get(ref) == "request"
            else (ref.rsplit(":", 1)[0], "page")
        )
        pages[group].append((ref, prose))
        for field, pattern in PATTERNS.items():
            for match in re.finditer(pattern, prose, re.IGNORECASE):
                value = match[1]
                if field.endswith("_percent"):
                    value = float(value)
                elif field == "date_of_birth":
                    try:
                        parsed = (
                            datetime.strptime(value, "%m/%d/%Y").date()
                            if "/" in value
                            else date.fromisoformat(value)
                        )
                        value = parsed.isoformat()
                    except ValueError:
                        continue
                record(field, value, [ref])
    for items in pages.values():
        text = " ".join(prose for _, prose in items)
        offsets = []
        start = 0
        for ref, prose in items:
            offsets.append((start, start + len(prose), ref))
            start += len(prose) + 1

        for match in re.finditer(NAME, text, re.IGNORECASE):
            name = match[1].strip().rstrip(".")
            if (
                re.fullmatch(r"[^\W\d_]+(?:[ ,.'’\-]+[^\W\d_]+)*", name)
                and 2 <= len(name_parts(name)) <= 9
            ):
                record("name", name, overlapping_refs(offsets, match.start(1), match.end(1)))

        # Category and numbers from precise labels in current direct records.
        # Competing lesion values remain visible to the readers, who interpret scope.
        for ref, prose in items:
            role = roles.get(ref)
            if role == "request":
                for field, heading in FORM_FIELDS.items():
                    delimiter = r"\s*:\s*" if field != "diagnoses" else r"(?:\s*:\s*|\s+)"
                    for m in re.finditer(
                        r"\b" + heading + delimiter + r"(.+?)" + FORM_BOUNDARY, prose, re.IGNORECASE
                    ):
                        raw = m[1].strip().rstrip(".").strip()
                        if field == "diagnoses":
                            for code in re.findall(ICD_CODE, raw, re.IGNORECASE):
                                record(field, code.upper(), [ref])
                        elif field == "requested_date":
                            value = iso_date(raw)
                            if value:
                                record(field, value, [ref])
                        elif raw:
                            record(field, raw, [ref])
            if role in ("imaging", "consult", "request"):
                if re.search(
                    r"\b(?:prior|historical|previous(?:ly)?|superseded|example|threshold)\b",
                    prose,
                    re.IGNORECASE,
                ):
                    continue
                if role == "imaging":
                    for m in re.finditer(LUNG_CATEGORY, prose, re.IGNORECASE):
                        record("lung_rads", m[1].upper(), [ref])
                    for size in dimension_mm(prose):
                        record("nodule_size", size, [ref])
                if re.search(
                    r"\b(?:PET|FDG|nodule|lesion|uptake)\b", prose, re.IGNORECASE
                ) or re.match(r"^\s*[(]?SUV", prose, re.IGNORECASE):
                    for m in re.finditer(SUV, prose, re.IGNORECASE):
                        record("suv_max", float(m[1]), [ref])

        request_text = text if roles.get(items[0][0]) == "request" else ""
        for section in re.finditer(
            r"\b" + FORM_FIELDS["diagnoses"] + r"(?:\s*:\s*|\s+)(.+?)" + FORM_BOUNDARY,
            request_text,
            re.IGNORECASE,
        ):
            for code in re.finditer(ICD_CODE, section[1], re.IGNORECASE):
                offset = section.start(1)
                record(
                    "diagnoses",
                    code[0].upper(),
                    overlapping_refs(offsets, offset + code.start(), offset + code.end()),
                )
        for section in re.finditer(
            CPT_HEADING + r"(" + CPT_CODE + r".*?)" + CPT_END, request_text, re.IGNORECASE
        ):
            for code in re.finditer(CPT_CODE, section[1], re.IGNORECASE):
                offset = section.start(1)
                record(
                    "cpt_codes",
                    code[0].upper(),
                    overlapping_refs(offsets, offset + code.start(), offset + code.end()),
                )
        header = re.search(TABLE_HEADER, text, re.IGNORECASE)
        if header:
            spirometry = re.split(
                r"\b(?:lung volumes|diffusion capacity|quality assessment|parameter)\b",
                text[header.end() :],
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0]
            for row in re.finditer(FEV1_ROW, spirometry, re.IGNORECASE):
                refs = overlapping_refs(offsets, header.start(), header.end()) + overlapping_refs(
                    offsets, header.end() + row.start(), header.end() + row.end()
                )
                record("fev1_percent", float(row[1]), refs)
        # The primary diffusion table is a valid citation even when prose elsewhere
        # repeats the result. Anchor the row and its percent-predicted column.
        diffusion = re.search(
            r"\bDIFFUSION CAPACITY\s+Parameter\s+Measured\s+Predicted\s+%\s*Predicted\s+Interpretation\s+"
            r"DLCO\s*\([^)]*\)\s+\d+(?:\.\d+)?\s+\d+(?:\.\d+)?\s+(\d+(?:\.\d+)?)%",
            text,
            re.IGNORECASE,
        )
        if diffusion:
            record(
                "dlco_percent",
                float(diffusion[1]),
                overlapping_refs(offsets, diffusion.start(1), diffusion.end(1)),
            )
    for change in corrections(passages, roles):
        record(change.field, change.previous, [change.previous_ref])
        record(change.field, change.current, [change.current_ref])
    return found
