"""Metered provider requests with a shared, transactional USD budget."""

import hashlib
import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .providers import (
    ADV,
    CLAUDE_MODELS,
    FAST,
    HAIKU,
    HAIKU_55,
    SONNET,
    SONNET_55,
    claude_usage,
    credential_name,
    http_request,
    request_payload,
)
from .providers import MAX_OUTPUT as MAX_OUTPUT  # noqa: PLC0414 - public API re-export.
from .trace import event


@dataclass(frozen=True)
class Rates:
    """Standard US dollars per million tokens, with separate cache read and write rates."""

    input: float
    cached_input: float
    cache_write: float
    output: float

    def cost(self, input_tokens, cached_tokens, write_tokens, output_tokens):
        counts = (input_tokens, cached_tokens, write_tokens, output_tokens)
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError("Invalid usage token counts.")
        ordinary = input_tokens - cached_tokens - write_tokens
        if ordinary < 0:
            raise ValueError("Cache reads and writes exceed total input tokens.")
        return (
            ordinary * self.input
            + cached_tokens * self.cached_input
            + write_tokens * self.cache_write
            + output_tokens * self.output
        ) / 1_000_000


# OpenAI uses implicit 30-minute caching. Claude requests use standard service without explicit caching.
# https://platform.claude.com/docs/en/about-claude/pricing
# https://developers.openai.com/api/docs/pricing
PRICES = {
    HAIKU: Rates(input=1.0, cached_input=0.10, cache_write=1.25, output=5.0),
    SONNET: Rates(input=3.0, cached_input=0.30, cache_write=3.75, output=15.0),
    HAIKU_55: Rates(input=0.10, cached_input=0.01, cache_write=0.125, output=0.50),
    SONNET_55: Rates(input=2.0, cached_input=0.10, cache_write=2.50, output=10.0),
    FAST: Rates(input=0.10, cached_input=0.01, cache_write=0.125, output=0.50),
    ADV: Rates(input=2.0, cached_input=0.10, cache_write=2.5, output=10.0),
}
HAIKU_55_LONG = Rates(input=0.50, cached_input=0.05, cache_write=0.625, output=2.50)


def rates_for(model, input_tokens):
    """Haiku 5.5 prices the entire request by total input, including reads and writes."""
    if model == HAIKU_55 and input_tokens > 100_000:
        return HAIKU_55_LONG
    return PRICES[model]


def api_key(env_file, model=FAST):
    variable = credential_name(model)
    key = os.getenv(variable, "").strip()
    if not key and env_file:
        try:
            lines = Path(env_file).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            lines = ()
        for line in lines:
            name, _, value = line.partition("=")
            if name.strip() == variable:
                key = value.strip().strip('"').strip("'").strip()
                break
    if not key:
        raise ValueError(f"Set {variable} or pass --env-file.")
    return key


def db_open(path):
    if str(path) != ":memory:":
        # SQLite journals inherit the database's access mode on POSIX.
        descriptor = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(descriptor)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS calls
        (id integer primary key, fingerprint text, label text, model text, reserved real,
         measured real, usage text, seconds real, result text, error text)""")
    return con


class MalformedAssessment(RuntimeError):
    """A completed final message that cannot be read as a JSON assessment."""

    def __init__(self, message, call_id=None):
        super().__init__(message)
        self.call_id = call_id


def final_messages(output):
    """Select visible final messages. Reasoning and intermediate messages stay private."""
    messages = [item for item in output if item.get("type") == "message"]
    finals = [item for item in messages if item.get("phase") == "final_answer"]
    if not finals:
        finals = [item for item in messages if item.get("phase") is None]
    return finals


def assessment_from_output(output):
    """Read just the final structured message, keeping clinical text out of diagnostics."""
    finals = final_messages(output)
    if not finals:
        raise MalformedAssessment("The API returned no final assessment message.")
    if len(finals) != 1:
        raise MalformedAssessment("The API returned multiple possible final assessment messages.")
    parts = finals[0]["content"]
    if any(part.get("type") == "refusal" for part in parts):
        raise RuntimeError("The model declined to produce the requested assessment.")
    text = "".join(part["text"] for part in parts if part.get("type") == "output_text")
    if not text.strip():
        raise MalformedAssessment("The final assessment message contained no text.")
    try:
        assessment = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MalformedAssessment(
            f"The final assessment was invalid JSON (line {exc.lineno}, column {exc.colno}, "
            f"{len(text)} characters)."
        ) from None
    if not isinstance(assessment, dict):
        raise MalformedAssessment("The final assessment was JSON but was not an object.")
    return assessment


def validate_shape(value, schema):
    """Check the JSON Schema keywords emitted by this app before accepting a reading."""
    if not isinstance(value, dict):
        raise MalformedAssessment("The final assessment was JSON but was not an object.")
    json_types = {
        dict: "object",
        list: "array",
        str: "string",
        int: "number",
        float: "number",
        bool: "boolean",
        type(None): "null",
    }

    def check(item, rule, path):
        if "$ref" in rule:
            rule = schema["$defs"][rule["$ref"].removeprefix("#/$defs/")]
        if "anyOf" in rule:
            if all(check(item, option, path) for option in rule["anyOf"]):
                return f"{path} does not match an allowed alternative"
            return None
        types = rule.get("type", [])
        if isinstance(types, str):
            types = [types]
        if types and json_types[type(item)] not in types:
            return f"{path} must have type {' or '.join(types)}"
        if isinstance(item, float) and not math.isfinite(item):
            return f"{path} must be a finite number"
        if "enum" in rule and item not in rule["enum"]:
            return f"{path} is outside the allowed choices. {rule.get('description', '')}".rstrip()
        if "pattern" in rule and isinstance(item, str) and not re.fullmatch(rule["pattern"], item):
            return f"{path} has an invalid format. {rule.get('description', '')}".rstrip()
        if isinstance(item, dict):
            properties = rule.get("properties", {})
            for name in rule.get("required", ()):
                if name not in item:
                    return f"{path}.{name} is missing"
            if rule.get("additionalProperties") is False and item.keys() - properties.keys():
                return f"{path} contains an unexpected property"
            for name, constraint in properties.items():
                if name in item:
                    error = check(item[name], constraint, f"{path}.{name}")
                    if error:
                        return error
        if isinstance(item, list) and "items" in rule:
            for index, member in enumerate(item):
                error = check(member, rule["items"], f"{path}[{index}]")
                if error:
                    return error
        return None

    error = check(value, schema, "assessment")
    if error:
        raise MalformedAssessment(
            f"The final assessment violated the response schema: {error.rstrip('.')}."
        )


def call(database, key: str | Callable[[], str], cap, label, model, instructions, inputs, schema):
    claude = model in CLAUDE_MODELS
    limit_key = "max_tokens" if claude else "max_output_tokens"
    payload = request_payload(model, instructions, inputs, schema)
    raw = json.dumps(payload, ensure_ascii=False).encode()
    fingerprint = hashlib.sha256(raw).hexdigest()
    # A verifier must have its own reading even when both roles use the same model.
    verifier = label.rsplit("/", 1)[-1].startswith("blind-review")
    lookup = (fingerprint, verifier)
    con = db_open(database)
    try:
        con.execute("BEGIN IMMEDIATE")
        cached = con.execute(
            """SELECT * FROM calls WHERE fingerprint=? AND (label GLOB '*/blind-review*')=?
               AND result IS NOT NULL AND error IS NULL ORDER BY id DESC""",
            lookup,
        )
        for old in cached:
            try:
                result = json.loads(old["result"])
                validate_shape(result, schema)
            except (ValueError, MalformedAssessment):
                message = "Cached assessment failed response schema validation."
                con.execute("UPDATE calls SET error=? WHERE id=?", (message, old["id"]))
                event(
                    "api_cache_rejected",
                    label=label,
                    model=model,
                    call_id=old["id"],
                    reason=message,
                )
                continue
            con.commit()
            event(
                "api_cache_hit",
                label=label,
                model=model,
                call_id=old["id"],
                lookup_payload=payload,
                lookup_sha256=fingerprint,
                assessment=result,
                original_measured_usd=old["measured"],
                additional_usd=0.0,
            )
            return result, old["id"]
        # A deliberate resume can recover a truncated response. Keeping the logical
        # fingerprint ties the failed and successful attempts to the same stage.
        previous = con.execute(
            """SELECT usage, error FROM calls WHERE fingerprint=? AND (label GLOB '*/blind-review*')=?
               AND error IS NOT NULL ORDER BY id DESC LIMIT 1""",
            lookup,
        ).fetchone()
        if previous and previous["usage"]:
            spent_tokens = json.loads(previous["usage"])["output_tokens"]
            if spent_tokens >= payload[limit_key]:
                payload[limit_key] = min(32000, spent_tokens * 2)
            elif claude and previous["error"].startswith(
                ("The final assessment", "Claude did not return")
            ):
                # The logical request stays the same for budget attribution; the trace records the actual retry.
                payload["system"] += (
                    "\nThe previous submission failed validation. "
                    + previous["error"]
                    + " Submit the entire corrected record, including every top-level section."
                )
            raw = json.dumps(payload, ensure_ascii=False).encode()
        # UTF-8 bytes bound text-token length; allow for API framing and assume
        # every input token incurs the highest (cache-write) rate.
        max_input = len(raw) + 2048
        if max_input > 272_000:
            event(
                "api_request_blocked",
                label=label,
                model=model,
                reason="size",
                estimated_input_ceiling=max_input,
            )
            raise ValueError("Input exceeds the supported standard-price size.")
        ceiling = rates_for(model, max_input).cost(max_input, 0, max_input, payload[limit_key])
        used = con.execute(
            "SELECT coalesce(sum(coalesce(measured,reserved)),0) FROM calls"
        ).fetchone()[0]
        if used + ceiling > cap:
            event(
                "api_request_blocked",
                label=label,
                model=model,
                reason="budget",
                budget_usd=cap,
                committed_usd=used,
                reservation_usd=ceiling,
            )
            raise ValueError(
                f"Budget guard stopped {label}: committed/reserved USD {used:.3f}, next ceiling {ceiling:.3f}."
            )
        if callable(key):
            key = key()
        cid = con.execute(
            "INSERT INTO calls(fingerprint,label,model,reserved) VALUES(?,?,?,?)",
            (fingerprint, label, model, ceiling),
        ).lastrowid
        con.commit()
        start = time.monotonic()
        req = http_request(model, raw, key)
        try:
            event(
                "api_request",
                label=label,
                model=model,
                call_id=cid,
                payload=payload,
                request_sha256=hashlib.sha256(raw).hexdigest(),
                lookup_sha256=fingerprint,
                budget_usd=cap,
                committed_before_usd=used,
                reservation_usd=ceiling,
            )
            with urllib.request.urlopen(req, timeout=240) as resp:
                try:
                    data = json.load(resp)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise RuntimeError(
                        "The HTTP response body could not be decoded as JSON."
                    ) from None
            elapsed = time.monotonic() - start
            u = claude_usage(data["usage"]) if claude else data["usage"]
            details = u["input_tokens_details"]
            cost = rates_for(model, u["input_tokens"]).cost(
                u["input_tokens"],
                details["cached_tokens"],
                details["cache_write_tokens"],
                u["output_tokens"],
            )
            con.execute(
                "UPDATE calls SET measured=?,usage=?,seconds=? WHERE id=?",
                (cost, json.dumps(u), elapsed, cid),
            )
            con.commit()
            if claude:
                status = data["stop_reason"]
                # Keep only the assessment in the trace. Thinking blocks are private.
                finals = [block for block in data["content"] if block.get("type") == "tool_use"]
            else:
                status = data["status"]
                finals = final_messages(data.get("output", []))
            event(
                "api_response",
                label=label,
                model=model,
                call_id=cid,
                response_id=data.get("id"),
                status=status,
                final_messages=finals,
                incomplete_details=data.get("incomplete_details"),
                usage=data["usage"],
                elapsed_seconds=round(elapsed, 3),
                measured_usd=cost,
            )
            if claude:
                if status in {"max_tokens", "model_context_window_exceeded", "refusal"}:
                    raise RuntimeError(
                        f"Claude stopped before completing the assessment ({status})."
                    )
                if (
                    status != "tool_use"
                    or len(finals) != 1
                    or finals[0].get("name") != "case_record"
                ):
                    raise MalformedAssessment(
                        "Claude did not return exactly one case_record assessment."
                    )
                result = finals[0].get("input")
            else:
                if status != "completed":
                    raise RuntimeError(f"Incomplete response: {data.get('incomplete_details')}")
                result = assessment_from_output(data["output"])
            validate_shape(result, schema)
            con.execute("UPDATE calls SET result=? WHERE id=?", (json.dumps(result), cid))
            con.commit()
            event("api_result", label=label, model=model, call_id=cid, assessment=result)
            print(f"{label}: {elapsed:.1f}s, USD {cost:.5f}", flush=True)
            return result, cid
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            RuntimeError,
            sqlite3.Error,
        ) as exc:
            # Keep the full reservation on ambiguous failures; never silently retry a paid call.
            message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            if isinstance(exc, urllib.error.HTTPError):
                try:
                    detail = json.loads(exc.read()).get("error", {})
                except (ValueError, AttributeError):
                    detail = {}
                message = f"HTTP {exc.code} {detail.get('code') or detail.get('type')}: {detail.get('message', '')}"
            message = message.replace(key, "[redacted]") if key else message
            con.execute("UPDATE calls SET error=? WHERE id=?", (message, cid))
            con.commit()
            measured = con.execute("SELECT measured FROM calls WHERE id=?", (cid,)).fetchone()[0]
            event(
                "api_error",
                label=label,
                model=model,
                call_id=cid,
                error=message,
                measured_usd=measured,
                outstanding_reservation_usd=ceiling if measured is None else 0.0,
            )
            if isinstance(exc, MalformedAssessment):
                raise MalformedAssessment(message, call_id=cid) from None
            raise RuntimeError(f"{label}: {message}") from None
    finally:
        con.close()
