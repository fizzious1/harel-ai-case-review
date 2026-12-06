"""Controlled model readings and Responses API replies for offline tests."""

import io
import json
from copy import deepcopy

from harel_review.assess import OPTIONS, REQUIRED
from harel_review.evidence import FACTS, index_passages

# Keep the filenames deliberately opaque: provenance must come from the page.
RECORDS = {
    "a.pdf#1": "Request form.\n\nPatient: Rowan Ellis.\n\nDOB: 1959-02-18.\n\nRequested service: robotic transbronchial lung biopsy.\n\nCPT 31629.",
    "b.pdf#1": "Pulmonology note.\n\nThe biopsy is recommended.\n\nThe airway is accessible for the robotic approach.",
    "c.pdf#1": "Chest CT.\n\nThe right upper lobe nodule is suspicious for malignancy.",
    "d.pdf#1": "Laboratory report.\n\nThe patient laboratory panel is satisfactory.",
    "e.pdf#1": "Pulmonary function test.\n\nThe patient could tolerate the bronchoscopic procedure.",
}
TEST_PASSAGES = index_passages(RECORDS)


def supported_reading(ref=None, quote=None):
    facts = {
        name: {"value": [] if name in ("diagnoses", "cpt_codes") else None, "refs": []}
        for name in FACTS
    }
    facts["coagulation_status"] = {"value": "Unknown", "refs": []}
    for field, value, source in [
        ("name", "Rowan Ellis", "a.pdf#1:2"),
        ("date_of_birth", "1959-02-18", "a.pdf#1:3"),
        ("procedure", "robotic transbronchial lung biopsy", "a.pdf#1:4"),
        ("cpt_codes", ["31629"], "a.pdf#1:5"),
        ("tissue_recommendation", "The biopsy is recommended.", "b.pdf#1:2"),
    ]:
        facts[field] = {"value": value, "refs": [source]}
    criterion_refs = {
        "suspicious_nodule": ["c.pdf#1:2"],
        "tissue_sampling": ["b.pdf#1:2"],
        "procedure_fit": ["b.pdf#1:3"],
        "preliminary_tests": ["d.pdf#1:2", "e.pdf#1:2"],
    }
    return {
        "facts": facts,
        "lesion_labels": {"request": "A", "imaging": "A", "recommendation": "A"},
        "criteria": {
            key: {
                "status": "supported",
                "reason": "Evidence from the signed note.",
                "refs": [ref] if ref else refs,
                "quote": quote if quote is not None else TEST_PASSAGES[refs[0]],
            }
            for key, refs in criterion_refs.items()
        },
        "signals": {
            key: {
                "value": REQUIRED.get(key, "RUL"),
                "refs": {
                    "requested_lobe": ["a.pdf#1:4"],
                    "imaged_lobe": ["c.pdf#1:2"],
                    "recommended_lobe": ["b.pdf#1:2"],
                    "target_identity": ["a.pdf#1:4", "b.pdf#1:2", "c.pdf#1:2"],
                    "sampling_plan": ["b.pdf#1:2"],
                    "procedure_fit": ["b.pdf#1:3"],
                    "test_applicability": ["d.pdf#1:2", "e.pdf#1:2"],
                    "procedural_hold": ["d.pdf#1:2", "e.pdf#1:2"],
                }[key],
            }
            for key in OPTIONS
        },
        "material_conflicts": [],
        "discrepancies": [],
    }


def wire_reading(reading):
    """Express a controlled reading using the current provider response schema."""
    from example.replay import historical_form

    draft = historical_form(deepcopy(reading))
    for criterion in draft["criteria"].values():
        del criterion["quote"]
        criterion["quote_ref"] = next(iter(criterion["refs"]), None)
    name = draft["facts"]["name"]
    draft["patient_name_parts"] = {
        "verbatim": "Rowan Ellis" if name["value"] else None,
        "given": "Rowan" if name["value"] else None,
        "middle": None,
        "family": "Ellis" if name["value"] else None,
        "refs": name["refs"],
    }
    signals = draft["signals"]
    draft["sampling_evidence"] = {
        "action": {
            "value": "clinician_recommends_sampling",
            "refs": signals["sampling_plan"]["refs"],
        },
        "target": signals["recommended_lobe"],
        "link": {
            "value": "same_target",
            "explanation": "The consultation recommends the requested biopsy.",
            "refs": signals["target_identity"]["refs"],
        },
    }
    return draft


def response(value, *, status="completed", output_tokens=24):
    return io.BytesIO(
        json.dumps(
            {
                "status": status,
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": output_tokens,
                    "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 4},
                },
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(value)}],
                    }
                ],
            }
        ).encode()
    )
