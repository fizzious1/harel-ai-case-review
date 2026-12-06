"""Wire formats and pinned model choices for the two review roles."""

import json
import urllib.request

FAST = "gpt-6-luna"
ADV = "gpt-6.2-sol"
HAIKU = "claude-haiku-4-5-20251001"
SONNET = "claude-sonnet-4-6"
HAIKU_55 = "claude-haiku-5-5"
SONNET_55 = "claude-sonnet-5-5"
ALIASES = {
    "haiku": HAIKU,
    "sonnet": SONNET,
    "haiku-5.5": HAIKU_55,
    "sonnet-5.5": SONNET_55,
    "luna": FAST,
    "sol": ADV,
}
CLAUDE_MODELS = {HAIKU, SONNET, HAIKU_55, SONNET_55}
MAX_OUTPUT = 7200


def credential_name(model):
    return "ANTHROPIC_API_KEY" if model in CLAUDE_MODELS else "OPENAI_API_KEY"


def response_template(node):
    """Give Claude a compact outline of every section, including fields late in the tool schema."""
    if "properties" in node:
        return {name: response_template(field) for name, field in node["properties"].items()}
    if node.get("type") == "array":
        return [response_template(node["items"])]
    if "$ref" in node:
        return "<passage ID>"
    if "anyOf" in node:
        return " or ".join(response_template(choice) for choice in node["anyOf"])
    if "enum" in node:
        return "<" + " | ".join(map(str, node["enum"])) + ">"
    types = node.get("type", "value")
    return "<" + (" or ".join(types) if isinstance(types, list) else types) + ">"


def request_payload(model, instructions, inputs, schema):
    max_output = (
        14000
        if model in (ADV, SONNET, SONNET_55) and "criteria" in schema["properties"]
        else MAX_OUTPUT
    )
    if model in CLAUDE_MODELS:
        payload = {
            "model": model,
            "system": instructions
            + "\n\nOutput contract: submit all required sections together in one case_record. "
            "Use original evidence for the values. Placeholders below describe types. "
            "Empty arrays are allowed for absent evidence.\n"
            + json.dumps(response_template(schema), ensure_ascii=False),
            "messages": [{"role": "user", "content": inputs}],
            "max_tokens": max_output,
            "service_tier": "standard_only",
            "tools": [
                {
                    "name": "case_record",
                    "description": (
                        "Record the entire review in a single submission. Populate every required "
                        "top-level field, including empty collections when supported by the records. "
                        "The required fields are: "
                        + ", ".join(schema.get("required", schema["properties"]))
                        + ". Complete all sections before submitting. Each value must match its input schema."
                    ),
                    "input_schema": schema,
                }
            ],
            "tool_choice": {
                "type": "tool",
                "name": "case_record",
                "disable_parallel_tool_use": True,
            },
        }
        if model == SONNET_55:
            # Sonnet 5.5 rejects forced tools. Validate the returned tool and form in Python.
            payload["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
            payload["system"] += (
                "\nWhen you finish reviewing the evidence, call the case_record tool exactly once "
                "with the completed form. A prose reply cannot submit the review."
            )
        return payload
    return {
        "model": model,
        "instructions": instructions,
        "input": inputs,
        "store": False,
        "service_tier": "default",
        "prompt_cache_options": {"mode": "implicit", "ttl": "30m"},
        "max_output_tokens": max_output,
        "reasoning": {"effort": "medium" if model == ADV else "none"},
        "text": {
            "format": {
                "type": "json_schema",
                "name": "case_record",
                "strict": True,
                "schema": schema,
            }
        },
    }


def http_request(model, raw, key):
    if model in CLAUDE_MODELS:
        url = "https://api.anthropic.com/v1/messages"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        url = "https://api.openai.com/v1/responses"
        headers = {"Authorization": "Bearer " + key}
    return urllib.request.Request(url, raw, {**headers, "Content-Type": "application/json"})


def claude_usage(usage):
    """Claude reports uncached input separately from cache reads and writes."""
    ordinary = usage["input_tokens"]
    cached = usage.get("cache_read_input_tokens", 0)
    written = usage.get("cache_creation_input_tokens", 0)
    if any(type(count) is not int or count < 0 for count in (ordinary, cached, written)):
        raise ValueError("Invalid Claude input token counts.")
    return {
        "input_tokens": ordinary + cached + written,
        "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written},
        "output_tokens": usage["output_tokens"],
    }
