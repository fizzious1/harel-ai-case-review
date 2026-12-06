"""Render a portable case report from the recorded decision and indexed evidence."""

import base64
import hashlib
import json
import os
import re
from functools import lru_cache
from html import escape
from pathlib import Path
from urllib.parse import quote

from .reviewer_mismatches import fact_comparison, recorded_field, source_marks
from .source_checks import document_roles

ASSETS = Path(__file__).with_name("reviewer_assets")
ROLE_NAMES = {
    "lab": "Laboratory report",
    "pft": "Pulmonary function report",
    "request": "Request form",
    "consult": "Consultation",
    "imaging": "Imaging report",
}
SHORT_CRITERIA = {
    "suspicious_nodule": "Imaging suspicion",
    "tissue_sampling": "Sampling recommendation",
    "procedure_fit": "Suitability of the route",
    "preliminary_tests": "Preliminary tests",
}
STATE = {
    "supported": ("Supported", "good"),
    "insufficient": ("Insufficient evidence", "attention"),
    "conflicting": ("Conflicting evidence", "conflict"),
}
DEFER = re.compile(r"\b(?:defers?|deferred|postponed|on hold|active hold)\b", re.IGNORECASE)
# Known document headings. Clinical terms and identifiers such as COPD, DOB and MRN keep their case.
SOURCE_HEADING = re.compile(
    r"(?<!\w)(?:(?:FINDINGS|LUNGS AND AIRWAYS|PLEURA|MEDIASTINUM|CHEST WALL AND BONES|"
    r"IMPRESSION|INTERPRETATION|EXAMINATION|CLINICAL HISTORY|COMPARISON|TECHNIQUE|"
    r"OVERALL ASSESSMENT|QUALITY ASSESSMENT|ASSESSMENT|PLAN|PAST MEDICAL HISTORY|CURRENT MEDICATIONS):"
    r"|(?:ASSESSMENT|PLAN|PAST MEDICAL HISTORY|CURRENT MEDICATIONS)(?=\s+\d+\.\s))"
)
ABBREVIATION = re.compile(
    r"\b(?:Dr|Mr|Mrs|Ms|Prof|St|No|Fig|vs|e\.g|i\.e|etc|approx|al|[A-Z]|\d+)\.$", re.IGNORECASE
)


def href_from(path, target):
    try:
        return quote(Path(os.path.relpath(target, path.parent)).as_posix())
    except ValueError:  # Different Windows drives.
        return target.resolve().as_uri()


def json_hash(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def badge(text, tone):
    return f'<span class="badge {tone}"><i aria-hidden="true"></i>{escape(text)}</span>'


@lru_cache(maxsize=1)
def report_styles():
    """Embed the bundled fonts so a standalone report also renders offline."""
    css = (ASSETS / "desk.css").read_text(encoding="utf-8")
    for name in ("work-sans.woff2", "manrope.woff2", "source-code-pro.woff2", "symbols.ttf"):
        mime = "font/ttf" if name.endswith(".ttf") else "font/woff2"
        encoded = base64.b64encode((ASSETS / name).read_bytes()).decode("ascii")
        css = css.replace(f'url("{name}")', f"url(data:{mime};base64,{encoded})")
    licenses = (ASSETS / "font-licenses.txt").read_text(encoding="utf-8")
    return css + "\n/* Bundled font licenses\n" + licenses + "\n*/"


def icon(name):
    return f'<span class="symbol" aria-hidden="true">{name}</span>'


def rationale_html(text):
    """Break recorded prose at sentence or clause boundaries without rewriting it."""
    items = []
    start = 0
    for gap in re.finditer(r"(?<=;)\s+|(?<=[.!?])\s+(?=[A-Z])", text):
        part = text[start : gap.start()]
        if ABBREVIATION.search(part):
            continue
        items.append(part)
        start = gap.end()
    if not items:
        return f"<p>{escape(text)}</p>"
    items.append(text[start:])
    return (
        '<ul class="rationale-points">'
        + "".join(f"<li>{escape(part)}</li>" for part in items if part.strip())
        + "</ul>"
    )


def preferred_ref(item, passages):
    refs = item.get("refs", [])
    selected = item.get("quote_ref")
    if selected in refs and selected in passages:
        return selected
    excerpt = item.get("quote")
    if excerpt:
        for ref in refs:
            if excerpt in passages.get(ref, ""):
                return ref
    return next((r for r in refs if r in passages), None)


class Desk:
    def __init__(self, path, result, folder, historical):
        self.documents = {}
        self.sources = {}
        self.findings = {}
        passages = result.get("passages", {})
        self.sources_text = passages
        roles = document_roles(passages)
        for attachment in result.get("attachments", []):
            self.documents[attachment["filename"]] = dict(attachment)
        for ref, text in passages.items():
            filename, _, address = ref.rpartition("#")
            page, _, part = address.partition(":")
            if not (filename and page.isdecimal() and part.isdecimal()):
                continue
            document = self.documents.setdefault(filename, {"filename": filename})
            title = ROLE_NAMES.get(roles.get(ref, ""), filename)
            document.setdefault("title", title)
            self.sources[ref] = {
                "filename": filename,
                "title": title,
                "page": int(page),
                "passage": int(part),
                "text": text,
            }
        for name, doc in self.documents.items():
            doc.setdefault("title", name)
            if (
                not historical
                and Path(name).name == name
                and name.lower().endswith(".pdf")
                and (folder / name).is_file()
            ):
                doc["url"] = href_from(path, folder / name)
        for src in self.sources.values():
            url = self.documents[src["filename"]].get("url")
            if url:
                src["url"] = f"{url}#page={src['page']}"

    def add(self, key, title, detail, refs, preferred=None, **extra):
        refs = list(dict.fromkeys(refs))
        selected = (
            preferred
            if preferred in self.sources and preferred in refs
            else next((r for r in refs if r in self.sources), None)
        )
        self.findings[key] = dict(title=title, detail=detail, refs=refs, selected=selected, **extra)
        return key

    def cite(self, ref, key, *, compact=False):
        src = self.sources.get(ref)
        if not src:
            return f'<span class="missing">Unresolved reference · {escape(ref)}</span>'
        label = escape(f"{src['title']} · p. {src['page']}, passage {src['passage']}")
        visible = f"p. {src['page']}, passage {src['passage']}" if compact else label
        url = src.get("url", "#source-panel")
        return (
            f'<a class="cite" href="{escape(url)}" data-ref="{escape(ref)}" '
            f'data-finding="{escape(key)}" aria-label="{label}">{visible}</a>'
        )

    def citations(self, key, refs):
        return (
            '<div class="citations">'
            + "".join(self.cite(ref, key) for ref in dict.fromkeys(refs))
            + "</div>"
        )

    def actions(self, key):
        return (
            f'<div class="actions interactive"><button type="button" class="solid" data-feedback="confirm" '
            f'data-finding="{escape(key)}">Confirm finding</button>'
            f'<button type="button" data-feedback="correct" data-finding="{escape(key)}">Correct this finding</button></div>'
        )

    def row(self, key, state=None, extra=""):
        finding = self.findings[key]
        title = escape(finding["title"])
        detail = (
            rationale_html(finding["detail"]) if state else f"<p>{escape(finding['detail'])}</p>"
        )
        body = (
            f'<div class="finding-body">{detail}'
            + self.citations(key, finding["refs"])
            + extra
            + self.actions(key)
            + "</div>"
        )
        if state:
            return (
                f'<article class="finding" data-item="{escape(key)}"><header class="criterion-header">'
                f"<h3>{title}</h3>{badge(*state)}</header>{body}</article>"
            )
        return (
            f'<details class="finding" data-item="{escape(key)}"><summary>{title}</summary>'
            f"{body}</details>"
        )


def add_criteria(desk, result):
    rows = []
    primary = result.get("criteria", {})
    verifier = (result.get("verifier") or {}).get("criteria", {})
    for field, item in primary.items():
        other = verifier.get(field)
        different = other and other["status"] != item["status"]
        lead = other if different and item["status"] == "supported" else item
        refs = list(item["refs"]) + (other["refs"] if other else [])
        key = desk.add(
            "criterion." + field,
            SHORT_CRITERIA.get(field, field),
            lead["reason"],
            refs,
            preferred_ref(lead, desk.sources_text),
            primary_status=item["status"],
            verifier_status=other["status"] if other else None,
        )
        state = (
            ("Readers differ", "conflict")
            if different
            else STATE.get(item["status"], (item["status"], "neutral"))
        )
        extra = ""
        if other:
            readings = []
            for label, reading in (("Primary reader", item), ("Independent verifier", other)):
                readings.append(
                    f"<h4>{label} · {escape(reading['status'])}</h4>"
                    + rationale_html(reading["reason"])
                    + desk.citations(key, reading["refs"])
                )
            extra = (
                '<details class="comparison"'
                + (" open" if different else "")
                + "><summary>"
                + (
                    "Compare reader findings"
                    if different
                    else "Both readers reported " + escape(item["status"])
                )
                + "</summary>"
                + "".join(readings)
                + "</details>"
            )
        rows.append(
            (lead["status"] == "supported" and not different, key, desk.row(key, state, extra))
        )
    return sorted(rows, key=lambda row: row[0])


def add_issues(desk, result):
    reasons = result.get("review_reasons") or [
        {
            "reason": result["recommendation"]["reason"],
            "refs": result["recommendation"].get("refs", []),
        }
    ]
    # Fold only the recorded preliminary-tests explanation and its matching hold conflict.
    # Other reasons stay visible, even when they cite exactly the same document.
    groups = []
    used = set()
    for reader in (result.get("primary"), result.get("verifier")):
        if not reader:
            continue
        hold = reader.get("signals", {}).get("procedural_hold", {})
        prelim = reader.get("criteria", {}).get("preliminary_tests", {})
        if hold.get("value") != "active" or not hold.get("refs"):
            continue
        messages = {"Preliminary tests — " + prelim.get("reason", "").strip()}
        messages.update(
            c["detail"]
            for c in reader.get("material_conflicts", [])
            if set(c["refs"]) == set(prelim.get("refs", [])) and DEFER.search(c["detail"])
        )
        indexes = [
            i
            for i, reason in enumerate(reasons)
            if i not in used
            and reason["reason"] in messages
            and set(hold["refs"]).issubset(reason["refs"])
            and DEFER.search(reason["reason"])
        ]
        if indexes:
            ref = next((r for r in hold["refs"] if r in desk.sources), None)
            groups.append((indexes, "Documented procedural hold", ref))
            used.update(indexes)
    # Join related checks only when the recorded field and cited evidence both match.
    by_field = {}
    for i, reason in enumerate(reasons):
        if i in used:
            continue
        field = recorded_field(reason, result)
        if field:
            by_field.setdefault((field, frozenset(reason["refs"])), []).append(i)
        else:
            groups.append(([i], "", None))
    comparisons = {}
    for (field, _), indexes in by_field.items():
        view = fact_comparison(field, result, reasons[indexes[0]]["refs"])
        comparisons[indexes[0]] = view
        groups.append(
            (indexes, "Discrepancy in recorded values", next(iter(view["highlights"]), None))
        )
    keys = []
    for indexes, title, preferred in sorted(groups, key=lambda group: min(group[0])):
        entries = [reasons[i] for i in indexes]
        refs = [ref for entry in entries for ref in entry["refs"]]
        phrase = None
        if preferred and title == "Documented procedural hold":
            phrase = re.search(
                r"(?:^|, but )(anesthesia explicitly defers this biopsy)\b",
                desk.sources[preferred]["text"],
                re.IGNORECASE,
            )
            if phrase:
                title = "Anesthesia deferred the biopsy"
        comparison = comparisons.get(indexes[0])
        detail = comparison["detail"] if comparison else entries[0]["reason"]
        key = desk.add(
            f"referral.{indexes[0]}",
            title or "Reason for referral",
            detail,
            refs,
            preferred,
            recorded_reasons=entries,
        )
        if comparison:
            desk.findings[key]["comparison"] = {
                "columns": comparison["columns"],
                "rows": comparison["rows"],
            }
            desk.findings[key]["highlights"] = comparison["highlights"]
        if phrase:
            desk.findings[key]["highlights"] = source_marks(
                desk.sources_text, {preferred: [phrase[1]]}
            )
        keys.append(key)
    return keys


def comparison_table(desk, key):
    comparison = desk.findings[key]["comparison"]
    headers = "".join(f'<th scope="col">{escape(label)}</th>' for label in comparison["columns"])
    rows = []
    for cells in comparison["rows"]:
        row = []
        for cell in cells:
            value = cell["text"]
            emphasis = cell.get("emphasis")
            text = escape(value)
            if emphasis and value.endswith(emphasis):
                text = escape(value[: -len(emphasis)]) + "<mark>" + escape(emphasis) + "</mark>"
            links = "".join(desk.cite(ref, key, compact=True) for ref in cell.get("refs", []))
            row.append(f"<td><span>{text}</span>{links}</td>")
        rows.append("<tr>" + "".join(row) + "</tr>")
    return (
        '<table class="mismatch-table"><caption class="sr-only">Recorded values for '
        + escape(desk.findings[key]["title"])
        + "</caption><thead><tr>"
        + headers
        + "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def marked_passage(text, spans):
    def highlighted(start, end):
        pieces = []
        cursor = start
        for left, right in spans:
            left, right = max(left, start), min(right, end)
            if left < right:
                pieces.extend(
                    [escape(text[cursor:left]), "<mark>" + escape(text[left:right]) + "</mark>"]
                )
                cursor = right
        return "".join(pieces) + escape(text[cursor:end])

    pieces = []
    cursor = 0
    for heading in SOURCE_HEADING.finditer(text):
        pieces.append(highlighted(cursor, heading.start()))
        pieces.append(
            '<strong class="source-heading">' + highlighted(*heading.span()) + "</strong>"
        )
        cursor = heading.end()
    return "".join(pieces) + highlighted(cursor, len(text))


def passage_templates(desk):
    """Reuse server-rendered headings and highlights when the reviewer changes citations."""
    templates = []
    for ref, source in desk.sources.items():
        if SOURCE_HEADING.search(source["text"]):
            templates.append(
                f'<template id="passage:{escape(ref)}">{marked_passage(source["text"], [])}</template>'
            )
    for key, finding in desk.findings.items():
        for ref, spans in finding.get("highlights", {}).items():
            if ref not in desk.sources:
                continue
            content = marked_passage(desk.sources[ref]["text"], spans)
            templates.append(
                f'<template id="marked:{escape(key)}:{escape(ref)}">{content}</template>'
            )
    return "".join(templates)


def source_panel(desk, key):
    finding = desk.findings[key]
    ref = finding["selected"]
    src = desk.sources.get(ref, {})
    origin = src.get("url")
    address = f"{src['filename']} · Page {src['page']} · Passage {src['passage']}" if src else ""
    related = [r for r in finding["refs"] if r != ref]
    more = desk.citations(key, related)
    excerpt = marked_passage(
        src.get("text", "No indexed passage accompanies this finding."),
        finding.get("highlights", {}).get(ref, []),
    )
    return (
        f'<aside id="source-panel" aria-label="Evidence for the selected finding" tabindex="-1">'
        '<div class="panel-top"><span class="eyebrow">Source evidence</span>'
        f'<span id="source-finding">{escape(finding["title"])}</span></div>'
        f'<h2 id="source-title">{escape(src.get("title", "Source unavailable"))}</h2>'
        f'<p id="source-address" class="meta">{escape(address)}</p>'
        f'<div class="extract"><span class="eyebrow">Captured passage</span><blockquote id="source-text">{excerpt}</blockquote></div>'
        f'<a id="open-pdf" class="pdf-link" target="_blank" rel="noopener" '
        + (f'href="{escape(origin)}"' if origin else "hidden")
        + f">{icon('open_in_new')} Open original PDF page</a>"
        '<div id="related-sources"'
        + ("" if related else " hidden")
        + '><h3>Other cited passages</h3><div id="source-list">'
        + more
        + "</div></div></aside>"
    )


def case_heading(result, case_label):
    request = result.get("request") or {}
    patient = result.get("patient") or {}
    meta = [f"<span>{escape(case_label)}</span>"]
    if result.get("case_id"):
        meta.append(f'<span class="print-case-id">{escape(str(result["case_id"]))}</span>')
    codes = request.get("cpt_codes")
    if codes:
        code_text = ", ".join(map(str, codes)) if isinstance(codes, list) else str(codes)
        meta.append(f'<span class="codes">CPT {escape(code_text)}</span>')
    if request.get("requested_date"):
        meta.append(f'<span class="date">Requested {escape(str(request["requested_date"]))}</span>')
    procedure = request.get("procedure") or "Prior authorization request"
    procedure, _, target = (procedure[:1].upper() + procedure[1:]).partition(" of ")
    target_line = (
        f'<p class="case-target">{escape(target[:1].upper() + target[1:])}</p>' if target else ""
    )
    identity = " · ".join(
        f"{label} {escape(str(patient[field]))}"
        for field, label in (("date_of_birth", "DOB"), ("mrn", "MRN"))
        if patient.get(field)
    )
    info = []
    if patient.get("name") or identity:
        info.append(
            f"<span>{icon('person')}{escape(str(patient.get('name') or ''))} <small>{identity}</small></span>"
        )
    provider = " · ".join(
        escape(str(request[field])) for field in ("physician", "facility") if request.get(field)
    )
    if provider:
        info.append(f"<span>{icon('stethoscope')}{provider}</span>")
    return (
        f'<div class="case-heading"><p class="case-meta">{"".join(meta)}</p><h1>{escape(procedure)}</h1>'
        + target_line
        + (f'<div class="patient-line">{"".join(info)}</div>' if info else "")
        + "</div>"
    )


def case_sections(sections):
    tabs, panels = [], []
    for key, glyph, label, contents in sections:
        selected = "false" if tabs else "true"
        tab_index = -1 if tabs else 0
        tabs.append(
            f'<button type="button" id="tab-{key}" role="tab" aria-controls="view-{key}" '
            f'aria-selected="{selected}" tabindex="{tab_index}">'
            f"{icon(glyph)}{escape(label)}</button>"
        )
        panels.append(
            f'<div id="view-{key}" role="tabpanel" aria-labelledby="tab-{key}" class="tabpage" tabindex="0">'
            + contents
            + "</div>"
        )
    return (
        '<div class="section-tabs" role="tablist" aria-label="Case sections">'
        + "".join(tabs)
        + "</div>"
        + "".join(panels)
    )


def render_review(path, result, folder, json_path, *, historical):
    desk = Desk(path, result, folder, historical)
    decision = result["recommendation"]
    manual = decision["status"] == "MANUAL_REVIEW"
    provenance, run = result.get("provenance", {}), result.get("run") or {}
    case_label = provenance.get("case_label") or "Prior authorization"
    case_id = str(result.get("case_id") or "")
    case = f"{case_label} · {case_id}" if case_id else case_label
    disposition = "Needs human review" if manual else "Approved"
    decision_tone = "attention" if manual else "good"
    criteria = add_criteria(desk, result)
    issues = add_issues(desk, result) if manual else []
    decision_key = desk.add(
        "recommendation", disposition, decision["reason"], decision.get("refs", [])
    )
    first = issues[0] if issues else (criteria[0][1] if criteria else decision_key)
    inventory = list(desk.documents.values())
    warnings = [d for d in inventory if d.get("status") not in (None, "readable")]
    verifier = (
        ("Independently verified" if not manual else "Independent verifier completed")
        if result.get("verifier")
        else (
            "Independent verification did not run"
            if result.get("primary")
            else "Referred at document intake"
        )
    )
    if result.get("invalid_form_role"):
        verifier = (
            "Primary reader form invalid"
            if result["invalid_form_role"] == "primary"
            else "Independent verifier form invalid"
        )
    case_number = f'<span class="case-number">/ &nbsp;{escape(case_id)}</span>' if case_id else ""
    version = result.get("policy_version")
    version_tag = f'<span class="version">{escape(version)}</span>' if version else ""
    head = (
        '<header class="mast"><div class="mast-inner"><a href="#overview" class="brand"><span class="brand-mark" aria-hidden="true">H</span>'
        f'Authorization review{case_number}</a><nav aria-label="Report">{version_tag}'
        f'<button class="print interactive" type="button" id="print">{icon("description")} Print brief</button></nav></div></header>'
    )
    hero = (
        f'<header class="case-header">{case_heading(result, case_label)}'
        f'<div class="decision {decision_tone}"><span class="eyebrow">System recommendation'
        f"{icon('policy' if manual else 'check_circle')}</span>"
        f'<strong class="decision-result">{disposition}</strong>'
        f'<span class="verification">{escape(verifier)}</span></div></header>'
    )
    if historical:
        hero += '<p class="notice">Historical report · Evidence is shown as captured during this review.</p>'
    if warnings:
        hero += (
            f'<p class="notice"><a href="#documents">Attachment warnings ({len(warnings)})</a></p>'
        )
    body = []
    criteria_note = ""
    if manual:
        body.append(
            '<section class="lead" id="referral-reasons"><h2 class="eyebrow">Reasons for manual review</h2>'
        )
        if criteria and all(row[0] for row in criteria):
            verifier_criteria = (result.get("verifier") or {}).get("criteria", {})
            verified = all(
                verifier_criteria.get(field, {}).get("status") == "supported"
                for field in result["criteria"]
            )
            reader = "Both readers" if verified else "The primary reader"
            count = len(criteria)
            criteria_note = f"{reader} marked all {count} clinical criteria supported."
            body.append(
                f'<p class="referral-intro">{criteria_note} The following '
                + ("issue triggered" if len(issues) == 1 else "issues triggered")
                + " manual review.</p>"
            )
        for key in issues:
            f = desk.findings[key]
            generic = f["title"] == "Reason for referral"
            body.append(
                f'<article class="issue"><h3>{escape(f["detail"] if generic else f["title"])}</h3>'
            )
            if f.get("comparison"):
                body.append(
                    f'<p class="issue-detail">{escape(f["detail"])}</p>'
                    + comparison_table(desk, key)
                )
            elif f["refs"]:
                body.append(desk.citations(key, f["refs"]))
            else:
                body.append(
                    '<p class="source-gap">No passage was cited for this reason.'
                    + (' <a href="#documents">Inspect source documents</a>.' if inventory else "")
                    + "</p>"
                )
            if not generic or len(f["refs"]) > 1:
                n = len(f["recorded_reasons"])
                label = (
                    f"{n} recorded checks and their sources"
                    if n > 1
                    else "Recorded explanation and sources"
                )
                body.append(f'<details class="reasoning"><summary>{label}</summary>')
                for rec in f["recorded_reasons"]:
                    body.append(
                        f"<p>{escape(rec['reason'])}</p>" + desk.citations(key, rec["refs"])
                    )
                body.append("</details>")
            body.append(desk.actions(key) + "</article>")
        body.append("</section>")
    else:
        summary = (
            "All four authorization criteria are supported"
            if len(criteria) == 4 and all(row[0] for row in criteria)
            else "Recommendation rationale"
        )
        # The standard approval reason concatenates the four readings already shown below.
        combined = " ".join(item["reason"] for item in result.get("criteria", {}).values())
        repeated = bool(combined) and decision["reason"] == combined
        opened = "" if repeated else " open"
        body.append(
            f'<section class="lead"><h2>{summary}</h2>'
            f'<details class="finding" data-item="{decision_key}"{opened}><summary>Full approval rationale and sources</summary>'
            f'<div class="finding-body">{rationale_html(decision["reason"])}'
            + desk.citations(decision_key, decision.get("refs", []))
            + "</div></details>"
            + desk.actions(decision_key)
            + "</section>"
        )
    if criteria:
        reason_link = (
            '<p class="criteria-hint">Clinical assessments · <a href="#referral-reasons">'
            "See why this case still needs review</a></p>"
            if criteria_note
            else ""
        )
        body.append(
            '<section class="criteria"><h2>Authorization criteria</h2>'
            + reason_link
            + "".join(row[2] for row in criteria)
            + "</section>"
        )
    else:
        body.append('<p class="empty">No clinical criteria were assessed for this packet.</p>')
    clinical, additional = [], []
    for group in ("patient", "request", "clinical_summary"):
        for field, value in (result.get(group) or {}).items():
            if value in (None, "", []):
                continue
            title = {
                "preprocedure_assessment": "Preprocedure workup",
                "mrn": "MRN",
                "cpt_codes": "CPT codes",
                "fev1_percent": "FEV1 (% predicted)",
                "dlco_percent": "DLCO (% predicted)",
            }.get(field, field.replace("_", " ").capitalize())
            value = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
            key = desk.add(
                group + "." + field, title, value, result.get("evidence", {}).get(field, [])
            )
            if field == "preprocedure_assessment":
                clinical.append(
                    '<section class="context"><h2>Workup and follow-up</h2>'
                    + desk.row(key)
                    + "</section>"
                )
            else:
                additional.append(desk.row(key))
    for i, observation in enumerate(result.get("observations", [])):
        title = (
            "Example author’s note"
            if observation.get("kind") == "curated_source_review"
            else "Source observation"
        )
        key = desk.add(f"observation.{i}", title, observation["detail"], observation["refs"])
        additional.append(desk.row(key))
    if additional:
        clinical.append(
            '<details class="group" open><summary>Patient details, clinical findings and notes</summary>'
            + "".join(additional)
            + "</details>"
        )
    documents = []
    for doc in inventory:
        title, name = escape(doc["title"]), escape(doc["filename"])
        link = (
            f'<a href="{escape(doc["url"])}" target="_blank" rel="noopener">{title} ↗</a>'
            if doc.get("url")
            else title
        )
        detail = doc.get("detail", "")
        documents.append(
            f"<li><div><strong>{link}</strong><small>{name}</small></div><div>{escape(doc.get('status', ''))}"
            f"<small>{escape(detail)}</small></div></li>"
        )
    audit = [f"<p>{escape(provenance.get('description', ''))}</p>"]
    for role, label in (("primary", "Primary reader"), ("verifier", "Independent verifier")):
        model = provenance.get(role + "_model") or provenance.get("model_ids", {}).get(role)
        if model:
            audit.append(f"<p><strong>{label}</strong> · {escape(model)}</p>")
        for i, item in enumerate((result.get(role) or {}).get("discrepancies", [])):
            key = desk.add(
                f"{role}.difference.{i}",
                label + " · reported difference",
                item["detail"],
                item["refs"],
            )
            audit.append(desk.row(key))
    if run:
        audit.append(
            f"<p>Completed {escape(run.get('finished_at', ''))} · Run <code>{escape(run.get('id', ''))}</code>"
            f"<br>Input SHA-256 <code>{escape(run.get('input_sha256', ''))}</code></p>"
        )
        if run.get("trace_file") and not historical:
            url = href_from(path, json_path.parent.parent / run["trace_file"])
            audit.append(f'<p><a href="{escape(url)}">Step-by-step JSONL trace</a></p>')
    audit.append(f'<a href="{escape(href_from(path, json_path))}">Full JSON result and audit</a>')
    files = (
        '<details class="appendix" id="documents" open><summary>Source documents</summary><ul class="documents">'
        + ("".join(documents) or "<li>No attachments recorded.</li>")
        + "</ul></details>"
        + '<details class="appendix" id="audit" open><summary>Audit trail and run details</summary>'
        + "".join(audit)
        + "</details>"
    )
    review_label = "Review findings" if manual else f"Criteria ({len(criteria)})"
    sections = [("review", "fact_check", review_label, "".join(body))]
    if clinical:
        sections.append(("clinical", "clinical_notes", "Clinical data", "".join(clinical)))
    sections.append(("files", "folder_open", f"Documents & audit ({len(inventory)})", files))
    main = (
        head
        + '<main id="overview"><div class="case">'
        + hero
        + '</div><div class="desk"><div class="findings">'
        + case_sections(sections)
        + "</div>"
        + source_panel(desk, first)
        + "</div></main>"
    )
    printed = ['<section class="print-brief"><p>Authorization review</p>', hero]
    if criteria_note:
        printed.append(
            f'<p class="referral-intro">{criteria_note} See the referral findings below.</p>'
        )
    printed_refs = set()
    printed_reasons = set()
    for key in issues + [row[1] for row in criteria]:
        f = desk.findings[key]
        label = f.get("primary_status", "")
        disagreement = bool(f.get("verifier_status") and f["verifier_status"] != label)
        status = "Readers differ" if disagreement else STATE.get(label, (label, ""))[0]
        suffix = f" · {escape(status)}" if status else ""
        printed.append(f"<article><h2>{escape(f['title'])}{suffix}</h2>")
        if disagreement:
            field = key.removeprefix("criterion.")
            for reader, name in (
                (result["primary"], "Primary reader"),
                (result["verifier"], "Independent verifier"),
            ):
                assessment = reader["criteria"][field]
                printed.append(
                    f"<p><strong>{name} · {escape(assessment['status'])}</strong></p>"
                    + rationale_html(assessment["reason"])
                    + desk.citations(key, assessment["refs"])
                )
        elif f["detail"] not in printed_reasons:
            printed.append(
                rationale_html(f["detail"]) if label else f"<p>{escape(f['detail'])}</p>"
            )
            printed_reasons.add(f["detail"].removeprefix("Preliminary tests — "))
        if f.get("comparison"):
            printed.append(comparison_table(desk, key))
        if f["selected"]:
            src = desk.sources[f["selected"]]
            if f["selected"] not in printed_refs:
                excerpt = marked_passage(
                    src["text"], f.get("highlights", {}).get(f["selected"], [])
                )
                printed.append(f"<blockquote>{excerpt}</blockquote>")
                printed_refs.add(f["selected"])
            printed.append(desk.cite(f["selected"], key))
        printed.append("</article>")
    workup = desk.findings.get("clinical_summary.preprocedure_assessment")
    if workup:
        printed.append(
            "<h2>Preprocedure workup</h2><p>"
            + escape(workup["detail"])
            + "</p>"
            + desk.citations("clinical_summary.preprocedure_assessment", workup["refs"])
        )
    printed.append("</section>")
    context = {
        "schema_version": 1,
        "report_sha256": json_hash(result),
        "case_id": result.get("case_id"),
        "run_id": run.get("id"),
        "input_sha256": run.get("input_sha256") or provenance.get("input_sha256"),
        "policy_version": result.get("policy_version"),
        "system_recommendation": decision["status"],
        "historical": historical,
    }
    data = json.dumps(
        {
            "context": context,
            "documents": inventory,
            "sources": desk.sources,
            "findings": desk.findings,
            "initial": first,
        },
        ensure_ascii=False,
    )
    data = data.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(case)} · {escape(disposition)}</title><style>"
        + report_styles()
        + f'</style></head><body data-decision="{escape(decision["status"])}"><a class="skip" href="#overview">Skip to findings</a>'
        + main
        + "".join(printed)
        + passage_templates(desk)
        + (ASSETS / "feedback.html").read_text(encoding="utf-8")
        + '<script type="application/json" id="review-data">'
        + data
        + "</script><script>"
        + (ASSETS / "desk.js").read_text(encoding="utf-8")
        + "</script></body></html>"
    )
