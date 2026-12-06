"""Score saved outcomes against the frozen key. No API calls are made."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from harel_review.document_input import load_passages
from harel_review.modes import LEGACY_REPORT_NAMES, WORKFLOW_REPORTS
from harel_review.report import save
from harel_review.run_state import input_digest
from harel_review.usage import ledger, totals

from .generate import verify


def score(fixtures, runs):
    key = verify(fixtures)
    ids = {mode: set() for mode in WORKFLOW_REPORTS["compare"]}
    with closing(
        sqlite3.connect((runs / "usage.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        calls, attempts = ledger(db)
    # A fresh benchmark ledger attributes unsuccessful attempts by packet and stage.
    failures = {mode: set() for mode in ids}
    verified_packets = set()
    corrections = {"primary": 0, "verifier": 0}
    rows = []
    for token, k in sorted(key.items()):
        row = {"case": token, "expected": k["expected"], "pair": k["pair"]}
        original = load_passages(fixtures / "inputs" / token)
        first_ids = {}
        packet = runs / token
        directories = {mode: packet / mode for mode in ids}
        if not any(path.is_dir() for path in directories.values()):
            directories = {mode: packet / old for old, mode in LEGACY_REPORT_NAMES.items()}
        for mode, call_ids in ids.items():
            r = json.loads((directories[mode] / "result.json").read_text(encoding="utf-8"))
            if r.get("processing_status") == "FAILED" and r.get("recommendation") is None:
                if r.get("run", {}).get("input_sha256") != input_digest(
                    fixtures / "inputs" / token
                ):
                    raise ValueError(f"Failed attempt does not match the frozen input: {token}")
                row[mode] = "NO_RESULT"
                row[mode + "_error"] = r["detail"]
                for i, call in calls.items():
                    packet, _, role = call["label"].partition("/")
                    if packet == token and (mode == "dual" or role.startswith("first")):
                        failures[mode].add(i)
                        if role.startswith("blind-review"):
                            verified_packets.add(token)
                continue
            if r.get("passages") != original:
                raise ValueError(f"Case result does not match the frozen input: {token}")
            if r["recommendation"]["status"] not in {"APPROVE", "MANUAL_REVIEW"}:
                raise ValueError(f"Unrecognized decision for {token}")
            requires_sol = mode == "dual" and row.get("single") == "APPROVE"
            all_calls = r["call_ids"]
            if "reader_call_ids" in r:
                chain = r["reader_call_ids"]
                primary, verifier = chain["primary"], chain["verifier"]
                if (
                    len(primary) not in (1, 2)
                    or len(verifier) not in ((1, 2) if requires_sol else (0,))
                    or all_calls != primary + verifier
                    or len(set(all_calls)) != len(all_calls)
                ):
                    raise ValueError(f"Unexpected reader count or call sequence for {token}")
                for label, sequence in (("first", primary), ("blind-review", verifier)):
                    for n, call_id in enumerate(sequence):
                        expected_label = f"{token}/{label}" + ("-correction" if n else "")
                        if calls.get(call_id, {}).get("label") != expected_label:
                            raise ValueError(
                                f"Reader call does not match packet and stage: {expected_label}"
                            )
                if mode == "dual":
                    corrections["primary"] += len(primary) - 1
                    corrections["verifier"] += max(0, len(verifier) - 1)
            else:
                if len(all_calls) != (2 if requires_sol else 1):
                    raise ValueError(f"Unexpected reader count for {token}")
                primary, verifier = all_calls[:1], all_calls[1:]
            if verifier:
                verified_packets.add(token)
            first_ids[mode] = primary
            row[mode] = r["recommendation"]["status"]
            row[mode + "_target_status"] = (
                None
                if r.get("invalid_form_role") == "primary"
                else r["criteria"][k["criterion"]]["status"]
            )
            if r["verifier"]:
                row["verifier_target_status"] = r["verifier"]["criteria"][k["criterion"]]["status"]
            call_ids.update(r["call_ids"])
        if "dual" in first_ids and first_ids.get("single") != first_ids["dual"]:
            raise ValueError("First pass was not shared.")
        rows.append(row)
    aggregate = {}
    for mode, call_ids in ids.items():
        billed = failures[mode] | {a for i in call_ids for a in attempts[i]}
        aggregate[mode] = {
            "correct": sum(r[mode] == r["expected"] for r in rows),
            "no_decision": sum(r[mode] == "NO_RESULT" for r in rows),
            "false_approvals": sum(
                r[mode] == "APPROVE" and r["expected"] == "MANUAL_REVIEW" for r in rows
            ),
            "unnecessary_referrals": sum(
                r[mode] == "MANUAL_REVIEW" and r["expected"] == "APPROVE" for r in rows
            ),
            "usage": totals(calls, billed),
        }
    delta = {
        k: round(v - aggregate["single"]["usage"][k], 9) if v is not None else None
        for k, v in aggregate["dual"]["usage"].items()
    }
    return {
        "modes": aggregate,
        "advanced_calls": len(verified_packets),
        "verifier_api_attempts": sum(
            c["label"].partition("/")[2].startswith("blind-review") for c in calls.values()
        ),
        "corrections": corrections,
        "incremental_usage": delta,
        "false_approvals_caught": sum(
            r["single"] == "APPROVE" and r["dual"] == r["expected"] == "MANUAL_REVIEW" for r in rows
        ),
        "added_referrals": sum(
            r["single"] == r["expected"] == "APPROVE" and r["dual"] == "MANUAL_REVIEW" for r in rows
        ),
        "ledger_measured_usage": totals(calls, calls),
        "rows": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("runs", type=Path)
    args = parser.parse_args(argv)
    report = score(args.fixtures, args.runs)
    output = args.runs / "benchmark-results.json"
    save(output, report)
    for mode, result in report["modes"].items():
        print(
            f"{mode}: {result['false_approvals']} false approvals, "
            f"{result['unnecessary_referrals']} eligible referrals, {result['no_decision']} missing decisions, "
            f"estimated USD {result['usage']['usd']:.4f}"
        )
    print(output)


if __name__ == "__main__":
    main()
