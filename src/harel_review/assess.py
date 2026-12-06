"""Evidence-first prior-authorization recommendations. Run one packet or a folder of packets."""

import json
import re
from importlib.resources import files
from typing import Any

from .api import ADV, FAST, MalformedAssessment, call
from .case_summary import enrich_findings
from .document_input import (
    CPT_TOKEN,
    ICD_TOKEN,
    InputNeedsReview,
    labeled_values,
    load_packet,
    require_readable_clinical_pages,
    searchable_pdf_pages,
)
from .evidence import (
    ASSESSMENT,
    CRITERIA,
    GROUPS,
    PACKET,
    STRING,
    array,
    citation_errors,
    obj,
    passage_text,
    restore_quotes,
)
from .fact_checks import fact_equivalent, source_fact_checks
from .measurements import applicable_correction, corrections
from .modes import WORKFLOW_REPORTS
from .report import save, write_report
from .source_checks import CRITERION_ROLES, criterion_provenance, document_roles
from .trace import event

VERSION = "harel-evidence-v4.3"
LOBES = ["RUL", "RML", "RLL", "LUL", "LLL", "unknown"]
OPTIONS = {
    "requested_lobe": LOBES,
    "recommended_lobe": LOBES,
    "imaged_lobe": LOBES,
    "target_identity": ["same_lesion", "different_lesion", "unknown"],
    "sampling_plan": ["current_affirmative", "deferred_or_withdrawn", "unknown"],
    "procedure_fit": ["supported_for_target", "unsuitable", "unknown"],
    "test_applicability": ["current_patient", "other_or_control", "unknown"],
    "procedural_hold": ["no_documented_barrier", "active", "unknown"],
}
REQUIRED = {
    "target_identity": "same_lesion",
    "sampling_plan": "current_affirmative",
    "procedure_fit": "supported_for_target",
    "test_applicability": "current_patient",
    "procedural_hold": "no_documented_barrier",
}
CRITERION_LABELS = {
    "suspicious_nodule": "Imaging findings",
    "tissue_sampling": "Tissue-sampling recommendation",
    "procedure_fit": "Procedure suitability",
    "preliminary_tests": "Preliminary tests",
}
SIGNAL_LABELS = {
    "requested_lobe": "the requested lobe",
    "recommended_lobe": "the lobe recommended for sampling",
    "imaged_lobe": "the imaged lobe",
    "target_identity": "the identity of the target lesion",
    "sampling_plan": "the current sampling plan",
    "procedure_fit": "the suitability of the requested route",
    "test_applicability": "whether the test results belong to this patient",
    "procedural_hold": "whether there is an active procedural hold",
}
SIGNAL_PROBLEMS = {
    "active": "An active hold is documented for the requested procedure.",
    "different_lesion": "The recommendation and request identify different lesions.",
    "deferred_or_withdrawn": "The clinician deferred or withdrew the sampling plan.",
    "unsuitable": "The requested route is unsuitable for the documented target.",
    "other_or_control": "The cited results belong to another patient or a control sample.",
}
SIGNALS = obj(
    {
        k: obj({"value": {"type": "string", "enum": v}, "refs": array(STRING)})
        for k, v in OPTIONS.items()
    }
)


def cited_choice(options):
    return obj({"value": {"type": "string", "enum": options}, "refs": array(STRING)})


ASSESS = obj(
    {
        **PACKET["properties"],
        "criteria": obj({k: obj({**ASSESSMENT["properties"], "quote": STRING}) for k in CRITERIA}),
        "signals": SIGNALS,
        "patient_name_parts": obj(
            {
                "given": {"type": ["string", "null"]},
                "middle": {"type": ["string", "null"]},
                "family": {"type": ["string", "null"]},
                "verbatim": {"type": ["string", "null"]},
                "refs": array(STRING),
            }
        ),
        "sampling_evidence": obj(
            {
                "action": cited_choice(
                    ["clinician_recommends_sampling", "no_current_recommendation", "unclear"]
                ),
                "target": cited_choice(LOBES),
                "link": obj(
                    {
                        "value": {
                            "type": "string",
                            "enum": ["same_target", "different_target", "unclear"],
                        },
                        "explanation": STRING,
                        "refs": array(STRING),
                    }
                ),
            }
        ),
        "lesion_labels": obj(
            {
                role: {"type": ["string", "null"]}
                for role in ("request", "imaging", "recommendation")
            }
        ),
    }
)
POLICY = (
    files("harel_review")
    .joinpath("prompts")
    .joinpath("clinical-review.md")
    .read_text(encoding="utf-8")
    .rstrip("\n")
)


def schema_for(passages, labels=None, roles=None):
    """Build the reader form from the packet’s passage IDs and labeled codes."""
    refs = list(passages)
    bounded = len(refs) <= 250 and sum(map(len, refs)) <= 14_000
    ref_type = {"$ref": "#/$defs/passage_id"} if bounded else {"type": "string"}

    def bind(node):
        if not isinstance(node, dict):
            return node
        return {
            key: array(ref_type) if key == "refs" else bind(value) for key, value in node.items()
        }

    schema = bind(ASSESS)
    for field, token in (("diagnoses", ICD_TOKEN), ("cpt_codes", CPT_TOKEN)):
        choices = sorted((labels or {}).get(field, {}))
        rule: dict[str, str | list[str]] = {
            "type": "string",
            "description": "Return a bare code without its description.",
        }
        if choices and len(choices) <= 250:
            rule["enum"] = choices
        else:
            rule["pattern"] = "^" + token + "$"
        schema["properties"]["facts"]["properties"][field]["properties"]["value"] = array(rule)
    if bounded:
        schema["$defs"] = {"passage_id": {"type": "string", "enum": refs}}
    for name, criterion in schema["properties"]["criteria"]["properties"].items():
        props = criterion["properties"]
        del props["quote"]
        props["quote_ref"] = {"anyOf": [ref_type, {"type": "null"}]}
        if roles:
            allowed = set.union(*CRITERION_ROLES[name])
            files_for_support = sorted(
                {ref.rsplit("#", 1)[0] for ref, role in roles.items() if role in allowed}
            )
            props["quote_ref"]["description"] = (
                "For a supported finding select its decisive quote from "
                + ", ".join(files_for_support)
                + ". Other cited passages may provide context."
            )
        criterion["required"] = list(props)
    return schema


def validate_reader(reading, passages, labels, roles, changes=None):
    if changes is None:
        changes = corrections(passages, roles)
    issues = citation_errors(reading, passages)
    for issue in issues:
        issue["kind"] = "repairable"
    checks = []

    def add(reason, refs=(), kind="material"):
        issues.append({"reason": reason, "refs": list(refs), "kind": kind})

    for required_role in ("request", "consult", "imaging", "lab", "pft"):
        if required_role not in roles.values():
            add(f"The {required_role} record could not be identified from the source headings.")
    for field, assessment in reading["criteria"].items():
        before = len(issues)
        reason = assessment["reason"].strip()
        if assessment["status"] != "supported" or not reason:
            add(
                f"{CRITERION_LABELS[field]} — {reason or 'Support is unclear.'}", assessment["refs"]
            )
        else:
            for error in criterion_provenance(
                field, assessment, passages, roles, structured="sampling_evidence" in reading
            ):
                add(error, assessment["refs"], "repairable")
        checks.append(
            {
                "field": field,
                "reader_status": assessment["status"],
                "refs": assessment["refs"],
                "selected_quote": assessment["quote"],
                "issues": issues[before:],
            }
        )
    for conflict in reading["material_conflicts"]:
        add(conflict["detail"] or "Unresolved material conflict.", conflict["refs"])

    signals = reading["signals"]
    lobe_fields = ("requested_lobe", "recommended_lobe", "imaged_lobe")
    target_refs = [ref for key in (*lobe_fields, "target_identity") for ref in signals[key]["refs"]]
    lesion_ids = {
        s.strip().casefold() for s in reading["lesion_labels"].values() if s and s.strip()
    }
    if len(lesion_ids) > 1:
        add("Explicit lesion identifiers disagree.", target_refs)
    lobes = {signals[key]["value"] for key in lobe_fields}
    if len(lobes) != 1 or "unknown" in lobes:
        add("Requested, recommended and imaged targets could not be reconciled.", target_refs)
    for name, signal in signals.items():
        if not signal["refs"] or any(ref not in passages for ref in signal["refs"]):
            add(f"{name} lacks valid references.", signal["refs"], "repairable")
        if name in REQUIRED and signal["value"] != REQUIRED[name]:
            preliminary = reading["criteria"]["preliminary_tests"]
            explains_hold = (
                signal["value"] == "active"
                and preliminary["status"] != "supported"
                and set(signal["refs"]).issubset(preliminary["refs"])
                and re.search(
                    r"deferr?|defer|on hold|active hold|postpone",
                    preliminary["reason"],
                    re.IGNORECASE,
                )
            )
            if not explains_hold:
                detail = SIGNAL_PROBLEMS.get(
                    signal["value"], f"The records do not establish {SIGNAL_LABELS[name]}."
                )
                add(detail, signal["refs"])

    sampling = reading.get("sampling_evidence")
    if sampling:
        for field, claim in sampling.items():
            refs = claim["refs"]
            if reading["criteria"]["tissue_sampling"]["status"] == "supported":
                if not refs or any(ref not in passages for ref in refs):
                    add(f"Sampling {field} needs a valid source citation.", refs, "repairable")
                if field == "action" and not any(
                    roles.get(r) in {"consult", "imaging"} for r in refs
                ):
                    add(
                        "The clinical sampling action needs a consultation or imaging citation.",
                        refs,
                        "repairable",
                    )
                if field in {"target", "link"} and not any(
                    roles.get(r) in {"request", "consult", "imaging"} for r in refs
                ):
                    add(
                        f"Sampling {field} needs a citation identifying the lesion.",
                        refs,
                        "repairable",
                    )
            checks.append({"field": f"sampling.{field}", **claim})
        if sampling["action"]["value"] != "clinician_recommends_sampling":
            add(
                "A current clinician recommendation for tissue sampling is absent or unclear.",
                sampling["action"]["refs"],
            )
        if sampling["target"]["value"] != signals["recommended_lobe"]["value"]:
            add(
                "The interpreted sampling target disagrees with the recommended lobe.",
                sampling["target"]["refs"],
            )
        if (
            sampling["link"]["value"] != "same_target"
            or not sampling["link"]["explanation"].strip()
        ):
            add(
                "The reader could not link the sampling action to the requested lesion.",
                sampling["link"]["refs"],
            )

    fact_issues, fact_checks = source_fact_checks(reading, passages, labels, roles, changes)
    return [*issues, *fact_issues], [*checks, *fact_checks]


COMPARABLE_FACTS = (
    "case_id",
    "name",
    "date_of_birth",
    "mrn",
    "procedure",
    "cpt_codes",
    "fev1_percent",
    "dlco_percent",
    "lung_rads",
    "suv_max",
    "nodule_size",
    "requested_date",
    "physician",
    "facility",
    "diagnoses",
    "coagulation_status",
)


def compare_readers(primary, verifier):
    checks = []
    issues = []

    def compare(field, first, second, refs, agrees, reason):
        checks.append(
            {"field": field, "first": first, "second": second, "agree": agrees, "refs": refs}
        )
        if not agrees:
            issues.append({"reason": reason, "refs": refs, "kind": "material"})

    for role, first in primary["lesion_labels"].items():
        second = verifier["lesion_labels"][role]
        refs = [
            ref
            for item in (primary, verifier)
            for ref in item["signals"]["target_identity"]["refs"]
        ]
        compare(
            f"lesion_labels.{role}",
            first,
            second,
            refs,
            (first or "").strip().casefold() == (second or "").strip().casefold(),
            f"Readers disagree on lesion identifier for {role}.",
        )
    for name in OPTIONS:
        a, b = primary["signals"][name], verifier["signals"][name]
        compare(
            name,
            a["value"],
            b["value"],
            a["refs"] + b["refs"],
            a["value"] == b["value"],
            f"Readers disagree on {SIGNAL_LABELS[name]}.",
        )
    for field in COMPARABLE_FACTS:
        a, b = primary["facts"][field], verifier["facts"][field]
        reason = f"Readers disagree on {field}."
        if field == "coagulation_status":
            reason = f"Readers disagree on coagulation status ({a['value']} versus {b['value']})."
        compare(
            field,
            a["value"],
            b["value"],
            a["refs"] + b["refs"],
            fact_equivalent(field, a["value"], b["value"]),
            reason,
        )
    return issues, checks


def publish(
    primary, passages, labels, primary_id, verifier=None, verifier_id=None, *, validations=None
):
    roles = document_roles(passages)
    changes = corrections(passages, roles)
    if validations is None:
        validations = [validate_reader(primary, passages, labels, roles, changes)]
        if verifier is not None:
            validations.append(validate_reader(verifier, passages, labels, roles, changes))
    issues = [issue for local_issues, _ in validations for issue in local_issues]
    if verifier is not None:
        cross_issues, comparisons = compare_readers(primary, verifier)
        issues.extend(cross_issues)
        event("reader_comparison", checks=comparisons, issues=cross_issues)
    grouped = {}
    for issue in issues:
        refs = grouped.setdefault(issue["reason"], {})
        refs.update(dict.fromkeys(ref for ref in issue["refs"] if ref in passages))
    review_reasons = [{"reason": msg, "refs": list(refs)} for msg, refs in grouped.items()]
    readings = [primary] if verifier is None else [primary, verifier]
    facts = primary["facts"]
    report: dict[str, Any] = {
        group: {k: facts[k]["value"] for k in keys}
        for group, keys in GROUPS.items()
        if group != "case"
    }
    report.update(
        case_id=facts["case_id"]["value"],
        policy_version=VERSION,
        criteria=primary["criteria"],
        review_reasons=review_reasons,
        recommendation={
            "status": "MANUAL_REVIEW" if issues else "APPROVE",
            "reason": " ".join(grouped)
            if issues
            else " ".join(a["reason"] for a in primary["criteria"].values()),
            "refs": list(dict.fromkeys(ref for item in review_reasons for ref in item["refs"]))
            if issues
            else list(
                dict.fromkeys(
                    ref
                    for reader in readings
                    for item in reader["criteria"].values()
                    for ref in item["refs"]
                    if ref in passages
                )
            ),
        },
        evidence={k: v["refs"] for k, v in facts.items()},
        primary=primary,
        verifier=verifier,
        labeled_values=labels,
        passages=passages,
        call_ids=[primary_id] + ([verifier_id] if verifier is not None else []),
    )
    if verifier is not None:
        first = primary["facts"]["coagulation_status"]
        second = verifier["facts"]["coagulation_status"]
        report["evidence"]["coagulation_status"] = list(
            dict.fromkeys(first["refs"] + second["refs"])
        )
        if first["value"] != second["value"]:
            report["clinical_summary"]["coagulation_status"] = "Unknown"
    enrich_findings(report)
    for field, values in labels.items():
        change = applicable_correction(field, values, changes)
        if change:
            name = "Pre-bronchodilator FEV1" if field == "fev1_percent" else "DLCO"
            report["observations"].append(
                {
                    "kind": "measurement_correction",
                    "detail": f"{name}: the source explicitly replaces {change.previous:g}% predicted with {change.current:g}% predicted.",
                    "refs": list(dict.fromkeys([change.previous_ref, change.current_ref])),
                }
            )
    return report


def assess(
    folder,
    output,
    mode,
    database,
    key,
    budget,
    *,
    reader=searchable_pdf_pages,
    model_call=None,
    primary_model=FAST,
    verifier_model=ADV,
):
    modes = WORKFLOW_REPORTS[mode]
    passages = {}
    try:
        passages, inventory = load_packet(folder, reader)
        roles = document_roles(passages)
        require_readable_clinical_pages(inventory, roles)
    except InputNeedsReview as error:
        inventory = getattr(error, "inventory", [])
        event("intake", attachments=inventory, passages=len(passages), detail=str(error))
        event("decision", status="MANUAL_REVIEW", reason=str(error), stage="intake")
        result = {
            "policy_version": VERSION,
            "case_id": None,
            "attachments": inventory,
            "provenance": {
                "type": "local_intake",
                "primary_model": None,
                "verifier_model": None,
                "description": "Local document intake referred the packet before model review.",
            },
            "criteria": {},
            "primary": None,
            "verifier": None,
            "recommendation": {
                "status": "MANUAL_REVIEW",
                "reason": str(error),
                "refs": [],
            },
            "review_reasons": [{"reason": str(error), "refs": []}],
            "call_ids": [],
        }
        for name in modes:
            write_report(output / name, result, folder)
        return {name: result for name in modes}
    event("intake", attachments=inventory, passages=len(passages))
    labels = labeled_values(passages)
    source = (
        "Current records\n"
        + passage_text(passages)
        + "\nLabeled values and source IDs\n"
        + json.dumps(labels)
    )

    schema = schema_for(passages, labels, roles)

    changes = corrections(passages, roles)
    event("source_index", passages=passages, document_roles=roles, labeled_values=labels)

    invoke = model_call or call

    def read(model, role):
        credential = key[model] if isinstance(key, dict) else key
        inputs = source
        ids = []
        for attempt in range(2):
            stage = role if attempt == 0 else role + "-correction"
            args = (
                database,
                credential,
                budget,
                f"{folder.name}/{stage}",
                model,
                POLICY,
                inputs,
                schema,
            )
            try:
                raw, cid = invoke(*args)
            except MalformedAssessment as error:
                if error.call_id is not None:
                    ids.append(error.call_id)
                issue = {"kind": "repairable", "reason": str(error), "refs": []}
                if attempt:
                    name = "Primary reader" if role == "first" else "Independent verifier"
                    issue["reason"] = (
                        f"{name} submitted an invalid form after one correction. {error}"
                    )
                    event(
                        "reader_check",
                        reader=role,
                        draft=2,
                        call_id=error.call_id,
                        checks=[],
                        issues=[issue],
                    )
                    return None, ids, [], ([issue], [])
                event("correction_requested", reader=role, issues=[issue])
                inputs = (
                    source
                    + "\n\nPython rejected the previous form. "
                    + str(error)
                    + "\nSubmit the complete corrected JSON object. Use the field types and choices in the schema."
                )
                continue
            ids.append(cid)
            reading, edits = restore_quotes(raw, passages)
            issues, checks = validate_reader(reading, passages, labels, roles, changes)
            event(
                "reader_check",
                reader=role,
                draft=attempt + 1,
                call_id=cid,
                checks=checks,
                signals=reading["signals"],
                lesion_labels=reading["lesion_labels"],
                issues=issues,
            )
            if not issues or attempt or any(i["kind"] != "repairable" for i in issues):
                return reading, ids, edits, (issues, checks)
            feedback = {"issues": issues, "draft": raw}
            event("correction_requested", reader=role, issues=issues)
            inputs = (
                source
                + "\n\nYour prior draft and Python checker feedback\n"
                + json.dumps(feedback)
                + "\nRe-read the cited sources, correct any extraction or citation error, and return "
                "the full assessment again. Preserve genuine contradictions, uncertainty and clinical "
                "restrictions. Re-evaluate affected criteria using only the original records."
            )

        raise AssertionError("Reader exhausted both attempts without a result.")

    def attach_provenance(result):
        result["attachments"] = inventory
        rejected = result.get("invalid_form_role")
        description = (
            "A reader submitted an invalid form after one correction. A human must review the packet."
            if rejected
            else "The readers interpreted the available sources. Python validated their evidence and applied the authorization criteria."
        )
        result["provenance"] = {
            "type": "model_workflow",
            "primary_model": primary_model,
            "verifier_model": verifier_model
            if (result["verifier"] is not None or rejected == "verifier")
            else None,
            "description": description,
        }

    def invalid_form(role, validation, previous=None):
        reason = validation[0][0]["reason"]
        base = previous or {
            "case_id": next(iter(labels["case_id"]))
            if len(labels.get("case_id", {})) == 1
            else None,
            "policy_version": VERSION,
            "criteria": {},
            "primary": None,
            "verifier": None,
            "passages": passages,
            "labeled_values": labels,
        }
        return {
            **base,
            "invalid_form_role": role,
            "recommendation": {"status": "MANUAL_REVIEW", "reason": reason, "refs": []},
            "review_reasons": [{"reason": reason, "refs": []}],
        }

    primary, first_ids, primary_edits, first_check = read(primary_model, "first")
    first = (
        publish(primary, passages, labels, first_ids[-1], validations=[first_check])
        if primary is not None
        else invalid_form("primary", first_check)
    )
    first["call_ids"] = first_ids
    first["reader_call_ids"] = {"primary": first_ids, "verifier": []}
    first["quote_restorations"] = {"first": primary_edits}
    results = {}
    if "single" in modes:
        results["single"] = first
    candidate = first["recommendation"]["status"] == "APPROVE"
    second_needed = "dual" in modes and candidate
    event(
        "routing",
        first_decision=first["recommendation"]["status"],
        run_sol=second_needed,
        reasons=first["review_reasons"],
        mode=mode,
    )
    if mode == "compare" and second_needed:
        attach_provenance(first)
        save(output / "completed-single.json", first)
    if "dual" in modes:
        dual = first
        if second_needed:
            verifier, second_ids, edits, second_check = read(verifier_model, "blind-review")
            if verifier is None:
                dual = invalid_form("verifier", second_check, first)
            else:
                dual = publish(
                    primary,
                    passages,
                    labels,
                    first_ids[-1],
                    verifier,
                    second_ids[-1],
                    validations=[first_check, second_check],
                )
            dual["call_ids"] = first_ids + second_ids
            dual["reader_call_ids"] = {"primary": first_ids, "verifier": second_ids}
            dual["quote_restorations"] = {"first": primary_edits, "blind_review": edits}
        results["dual"] = dual
    for name, result in results.items():
        attach_provenance(result)
        event(
            "decision",
            mode=name,
            recommendation=result["recommendation"],
            review_reasons=result["review_reasons"],
            reader_call_ids=result["reader_call_ids"],
        )
        write_report(output / name, result, folder)
    return results
