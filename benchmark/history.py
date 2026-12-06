"""Summarize the GPT-6 research run against the frozen packet key, offline."""

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def summary():
    key = json.loads((ROOT / "data/key.json").read_text(encoding="utf-8"))
    with (ROOT / "results/packet-outcomes.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    if len(rows) != len(key) or {r["case"] for r in rows} != key.keys():
        raise ValueError("Packet IDs differ from the frozen key.")
    for row in rows:
        if row["expected"] != key[row["case"]]["expected"]:
            raise ValueError("Expected decision differs from the key.")
        if any(
            row[m] not in {"APPROVE", "MANUAL_REVIEW", "NO_RESULT"} for m in ("luna", "luna_sol")
        ):
            raise ValueError("Unknown decision.")
    return {
        mode: {
            "correct": sum(r[mode] == r["expected"] for r in rows),
            "false_approvals": sum(
                r[mode] == "APPROVE" and r["expected"] == "MANUAL_REVIEW" for r in rows
            ),
            "eligible_referrals": sum(
                r[mode] == "MANUAL_REVIEW" and r["expected"] == "APPROVE" for r in rows
            ),
            "missing": sum(r[mode] == "NO_RESULT" for r in rows),
        }
        for mode in ("luna", "luna_sol")
    }


if __name__ == "__main__":
    print(json.dumps(summary(), indent=2))
