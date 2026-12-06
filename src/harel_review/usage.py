"""Cost attribution for completed stages and their attempts."""

import json

from .api import PRICES, rates_for


def stage(row):
    u = json.loads(row["usage"]) if row["usage"] else {}
    details = u.get("input_tokens_details", {})
    input_count, output_count = u.get("input_tokens", 0), u.get("output_tokens", 0)
    rates = rates_for(row["model"], input_count) if row["model"] in PRICES else None
    return {
        "call_id": row["id"],
        "label": row["label"],
        "model": row["model"],
        "input_tokens": input_count,
        "cached_input_tokens": details.get("cached_tokens", 0),
        "cache_write_tokens": details.get("cache_write_tokens", 0),
        "output_tokens": output_count,
        "reasoning_tokens": u.get("output_tokens_details", {}).get("reasoning_tokens", 0),
        "total_tokens": input_count + output_count,
        "usd": row["measured"],
        "uncached_usd": rates.cost(input_count, 0, 0, output_count) if rates else None,
        "seconds": round(row["seconds"] or 0, 3),
        "error": row["error"],
        "reserved_usd": row["reserved"],
        "unmetered_reserved_usd": row["reserved"] if row["measured"] is None else 0.0,
    }


def ledger(db):
    records = list(
        db.execute("SELECT *, (label GLOB '*/blind-review*') AS verifier FROM calls ORDER BY id")
    )
    calls = {r["id"]: stage(r) for r in records}
    attempts = {
        r["id"]: [
            a["id"]
            for a in records
            if a["fingerprint"] == r["fingerprint"]
            and a["verifier"] == r["verifier"]
            and a["id"] <= r["id"]
            and (a["id"] == r["id"] or a["error"])
        ]
        for r in records
    }
    return calls, attempts


def totals(calls, ids):
    fields = (
        "input_tokens",
        "cached_input_tokens",
        "cache_write_tokens",
        "output_tokens",
        "reasoning_tokens",
        "total_tokens",
        "usd",
        "uncached_usd",
        "unmetered_reserved_usd",
        "seconds",
    )
    result: dict[str, float | int | None] = {
        k: round(sum(calls[i][k] or 0 for i in ids), 9) for k in fields
    }
    if any(calls[i]["uncached_usd"] is None for i in ids):
        result["uncached_usd"] = None
    return result
