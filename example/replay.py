"""Replay Harel's supplied case offline, or select the synthetic referral example."""

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from harel_review.api import ADV, FAST, MalformedAssessment, validate_shape
from harel_review.assess import VERSION, assess
from harel_review.report import write_html_report, write_report

EXAMPLE = Path(__file__).resolve().parent
FIXTURES = EXAMPLE / "fixtures"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def historical_form(draft):
    """Map the two v4.1 lists to the current yes/no form for replay."""
    result = draft.copy()
    notes = result["discrepancies"]
    conflicts = result.pop("material_conflicts")
    result["discrepancies"] = [{**item, "affects_authorization": "no"} for item in notes] + [
        {**item, "affects_authorization": "yes"} for item in conflicts
    ]
    return result


def replay(folder, destination, fixture, source_notes=(), *, case_label=None):
    actual = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.iterdir())
        if p.is_file() and not p.name.startswith(".")
    }
    if actual != fixture["input_sha256"]:
        raise ValueError("The input files differ from those used to prepare this replay.")
    source_version = fixture["source_policy_version"]
    if source_version not in {"harel-evidence-v4.1", "harel-evidence-v4.2", VERSION}:
        raise ValueError("This recording uses an unsupported source policy version.")
    calls = iter(fixture["calls"])

    def recorded_call(database, key, budget, label, model, instructions, inputs, schema):
        draft = next(calls, None)
        stage = label.rsplit("/", 1)[-1]
        if draft is None or (draft["stage"], draft["model"]) != (stage, model):
            raise ValueError(f"The replay requires the recorded {model} draft for {stage}.")
        assessment = draft["assessment"]
        if source_version == "harel-evidence-v4.1":
            assessment = historical_form(assessment)
        try:
            if source_version == "harel-evidence-v4.2":
                # Validate the original form before translating its recorded choices.
                legacy_schema = deepcopy(schema)
                item = legacy_schema["properties"]["discrepancies"]["items"]
                item["properties"].pop("affects_authorization")
                answers = {
                    "billing_only": "no",
                    "context_only": "no",
                    "affects_authorization": "yes",
                }
                item["properties"]["impact"] = {"type": "string", "enum": list(answers)}
                item["required"] = list(item["properties"])
                validate_shape(assessment, legacy_schema)
                assessment = {
                    **assessment,
                    "discrepancies": [
                        {
                            "affects_authorization": answers[note["impact"]],
                            "detail": note["detail"],
                            "refs": note["refs"],
                        }
                        for note in assessment["discrepancies"]
                    ],
                }
            else:
                validate_shape(assessment, schema)
        except MalformedAssessment as error:
            raise ValueError(f"Invalid recording for {stage}: {error}") from error
        return assessment, draft["original_call_id"]

    with TemporaryDirectory() as staging:
        result = assess(folder, Path(staging), "dual", None, None, 0, model_call=recorded_call)[
            "dual"
        ]
    if next(calls, None) is not None:
        raise ValueError(
            "The recording contains an additional reader call that this workflow did not use."
        )
    passages = result["passages"]
    models = {"primary": FAST}
    if result["verifier"] is not None:
        models["verifier"] = ADV
    provenance = {
        "type": "recorded_replay",
        "description": "Offline replay of recorded GPT-6 assessments of these PDFs. Python verifies the sources and computes the recommendation.",
        "model_ids": models,
        "source_policy_version": fixture["source_policy_version"],
        "original_call_ids": result["call_ids"],
        "original_reader_call_ids": result["reader_call_ids"],
    }
    if case_label:
        provenance["case_label"] = case_label

    for note in source_notes:
        for ref, excerpt in note["excerpts"].items():
            if not excerpt or excerpt not in passages.get(ref, ""):
                raise ValueError(f"Source note no longer matches {ref}.")
        result["observations"].append(
            {
                "kind": "curated_source_review",
                "detail": note["detail"],
                "refs": list(note["excerpts"]),
            }
        )
    provenance["input_sha256"] = actual
    result.update(
        provenance=provenance, call_ids=[], reader_call_ids={"primary": [], "verifier": []}
    )
    write_report(destination, result, folder)
    return result


def replay_example(output_root, *, referral=False):
    if referral:
        folder = Path("manual-review")
        fixture = "referral-reading.json"
        notes = ()
        label = "Synthetic example with an anesthesia hold"
    else:
        folder = Path()
        fixture = "original-readings.json"
        notes = read_json(FIXTURES / "reviewed-source-notes.json")
        label = "Harel’s supplied case"
    destination = output_root / folder / "output/dual"
    inputs = EXAMPLE / folder / "input"
    result = replay(inputs, destination, read_json(FIXTURES / fixture), notes, case_label=label)
    if referral:
        return result, destination / "report.html"
    public_root = EXAMPLE.parent if output_root == EXAMPLE else output_root
    report = public_root / "Harel-case.html"
    write_html_report(report, result, inputs, destination / "result.json")
    return result, report


def build(output_root):
    """Rebuild both fixtures for callers verifying the complete example set."""
    supplied, _ = replay_example(output_root)
    referral, _ = replay_example(output_root, referral=True)
    return supplied, referral


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--referral", action="store_true", help="Replay the synthetic anesthesia-hold example."
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=EXAMPLE,
        help="Directory for the selected example's reports.",
    )
    args = parser.parse_args(argv)
    result, report = replay_example(args.output_root.resolve(), referral=args.referral)
    case = (
        "Synthetic referral example"
        if args.referral
        else f"Harel’s supplied case {result['case_id']}"
    )
    print(f"{case} · {result['recommendation']['status']}\n{report}")


if __name__ == "__main__":
    main()
