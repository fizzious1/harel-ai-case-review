"""Read digital PDFs and build the common extraction/review contract."""

import re
from copy import deepcopy

GROUPS = {
    "case": ["case_id"],
    "patient": ["name", "date_of_birth", "mrn"],
    "request": [
        "procedure",
        "cpt_codes",
        "requested_date",
        "physician",
        "facility",
        "diagnoses",
    ],
    "clinical_summary": [
        "finding",
        "nodule_size",
        "morphology",
        "lung_rads",
        "pet_ct",
        "suv_max",
        "malignancy_risk",
        "fev1_percent",
        "dlco_percent",
        "lab_status",
        "coagulation_status",
        "tissue_recommendation",
        "procedure_rationale",
        "preprocedure_assessment",
    ],
}
FIELDS = [field for group in GROUPS.values() for field in group]


def index_passages(pages):
    """Address each layout paragraph on its physical page, preserving names and wrapped text."""
    passages = {}
    for page, text in pages.items():
        blocks = re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
        normalized = (" ".join(block.split()) for block in blocks)
        for number, block in enumerate((block for block in normalized if block), 1):
            passages[f"{page}:{number}"] = block
    return passages


def passage_text(passages):
    return "\n".join(f"[{key}] {text}" for key, text in passages.items())


def obj(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def array(items):
    return {"type": "array", "items": items}


STRING = {"type": "string"}
REFS = array(STRING)
FACTS = {}
for field in FIELDS:
    value = {"type": ["string", "null"]}
    if field in ("suv_max", "fev1_percent", "dlco_percent"):
        value = {"type": ["number", "null"]}
    if field in ("cpt_codes", "diagnoses"):
        value = array(STRING)
    if field == "coagulation_status":
        value = {"type": "string", "enum": ["Normal", "Abnormal", "Unknown"]}
    FACTS[field] = obj({"value": value, "refs": REFS})
PACKET = obj(
    {
        "facts": obj(FACTS),
        "discrepancies": array(
            obj(
                {
                    "affects_authorization": {
                        "type": "string",
                        "enum": ["yes", "no"],
                        "description": "Does this discrepancy affect the authorization decision? Answer yes or no.",
                    },
                    "detail": STRING,
                    "refs": REFS,
                }
            )
        ),
    }
)
CRITERIA = {
    "suspicious_nodule": "Suspicious nodule requiring evaluation",
    "tissue_sampling": "Documented recommendation for tissue sampling",
    "procedure_fit": "Procedure matches the target and patient",
    "preliminary_tests": "Preliminary tests show no clear contraindication",
}
ASSESSMENT = obj(
    {
        "status": {
            "type": "string",
            "enum": ["supported", "insufficient", "conflicting"],
        },
        "reason": STRING,
        "refs": REFS,
    }
)


def citation_errors(packet, passages):
    errors = []
    records = list(packet["facts"].items())
    records.extend(("discrepancy", d) for d in packet["discrepancies"])
    records.extend(("material conflict", item) for item in packet.get("material_conflicts", []))
    for key, item in packet.get("criteria", {}).items():
        if item["status"] == "insufficient" and not item["refs"]:
            continue  # A missing record may have no passage to cite.
        records.append((key, item))
        if item["status"] == "conflicting" and len(set(item["refs"])) < 2:
            errors.append(
                {
                    "reason": f"{key} needs passages for both sides of the conflict",
                    "refs": item["refs"],
                }
            )
    for name, item in records:
        unknown_coagulation = name == "coagulation_status" and item["value"] == "Unknown"
        if (
            item.get("value", True) not in (None, [], "")
            and not item["refs"]
            and not unknown_coagulation
        ):
            errors.append({"reason": f"{name} has no supporting reference", "refs": []})
        errors.extend(
            {"reason": f"{name}: unknown reference {ref}", "refs": item["refs"]}
            for ref in item["refs"]
            if ref not in passages
        )
    return errors


def source_quote(quote, refs, passages, allow_formatting=False):
    """Resolve an exact source substring, optionally allowing a single presentation edit."""
    if not quote or not quote.strip():
        return None
    for ref in refs:
        text = passages.get(ref, "")
        if quote in text:
            return ref, quote
    if not allow_formatting:
        return None
    for ref in refs:
        text = passages.get(ref, "")
        if quote.startswith('"') and quote.endswith('"'):
            unwrapped = quote[1:-1]
            if unwrapped.strip() and unwrapped in text:
                return ref, unwrapped
        if quote.startswith("the ") and quote[4:].strip():
            original = "T" + quote[1:]
            if text.startswith(original):
                return ref, original
    return None


def restore_quotes(reading, passages):
    """Prepare the report’s discrepancy lists and restore the selected source quotations."""
    updated = deepcopy(reading)
    # Previous recordings and stored reports already have separate publication lists.
    if "material_conflicts" not in updated:
        entries = updated["discrepancies"]
        updated["material_conflicts"] = [
            item for item in entries if item["affects_authorization"] == "yes"
        ]
        updated["discrepancies"] = [
            item for item in entries if item["affects_authorization"] == "no"
        ]
    changes = []
    for criterion, item in updated["criteria"].items():
        if "quote_ref" in item:
            ref = item["quote_ref"]
            item["quote"] = passages.get(ref, "") if ref in item["refs"] else ""
            continue
        match = source_quote(item["quote"], item["refs"], passages, True)
        if match and match[1] != item["quote"]:
            changes.append(
                {
                    "criterion": criterion,
                    "ref": match[0],
                    "before": item["quote"],
                    "after": match[1],
                }
            )
            item["quote"] = match[1]
    return updated, changes
