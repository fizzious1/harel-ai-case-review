import io
import json
import os
import re
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmark.trace_report import event_body
from example.replay import historical_form
from harel_review import api, cli
from harel_review.providers import (
    ADV,
    ALIASES,
    CLAUDE_MODELS,
    FAST,
    HAIKU,
    HAIKU_55,
    SONNET,
    SONNET_55,
)
from harel_review.usage import ledger
from tests.helpers import response

EXAMPLE = Path(__file__).resolve().parents[1] / "example"


def claude_response(assessment, *, stop="tool_use", name="case_record", tokens=90):
    return io.BytesIO(
        json.dumps(
            {
                "id": "offline-message",
                "type": "message",
                "role": "assistant",
                "stop_reason": stop,
                "content": [
                    {"type": "tool_use", "id": "offline-tool", "name": name, "input": assessment}
                ],
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 11,
                    "cache_creation_input_tokens": 8,
                    "output_tokens": tokens,
                },
            }
        ).encode()
    )


class ProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.keys = self.root / "local.env"
        self.keys.write_text("ANTHROPIC_API_KEY=offline-claude\nOPENAI_API_KEY=offline-gpt\n")
        clean_env = patch.dict(os.environ, {"OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""})
        clean_env.start()
        self.addCleanup(clean_env.stop)
        transport = patch("urllib.request.urlopen")
        self.http = transport.start()
        self.addCleanup(transport.stop)
        self.drafts = [
            historical_form(r["assessment"])
            for r in json.loads((EXAMPLE / "fixtures/original-readings.json").read_text())["calls"]
        ]

    def run_cli(self, out, *flags, inputs=EXAMPLE / "input", budget="3"):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            cli.main(
                [
                    "--case",
                    str(inputs),
                    "--output",
                    str(out),
                    "--budget",
                    budget,
                    "--env-file",
                    str(self.keys),
                    *flags,
                ]
            )

    def test_single_uses_only_the_selected_primary_model(self):
        for alias, model in ALIASES.items():
            with self.subTest(primary=alias):
                out = self.root / alias
                reply = claude_response if model in CLAUDE_MODELS else response
                self.http.reset_mock()
                self.http.return_value = reply(self.drafts[0])
                self.run_cli(out, "--mode", "single", "--primary-model", alias)
                self.http.assert_called_once()
                self.assertEqual(json.loads(self.http.call_args.args[0].data)["model"], model)
                result = json.loads((out / "single/result.json").read_text())
                self.assertEqual(result["recommendation"]["status"], "APPROVE")
                self.assertIsNone(result["provenance"]["verifier_model"])

    def test_compare_reuses_the_primary_reading_for_each_model_pair(self):
        for primary, verifier in product(ALIASES, repeat=2):
            with self.subTest(primary=primary, verifier=verifier):
                out = self.root / (primary + "-" + verifier)
                args = [
                    "--primary-model",
                    primary,
                    "--verifier-model",
                    verifier,
                    "--mode",
                    "compare",
                ]
                models = [ALIASES[primary], ALIASES[verifier]]
                self.http.reset_mock()
                self.http.side_effect = [
                    claude_response(draft) if model in CLAUDE_MODELS else response(draft)
                    for model, draft in zip(models, self.drafts)
                ]
                self.run_cli(out, *args)
                requests = [c.args[0] for c in self.http.call_args_list]
                self.assertEqual(len(requests), 2)
                contexts = []
                for req, model in zip(requests, models):
                    payload = json.loads(req.data)
                    headers = {k.lower(): v for k, v in req.header_items()}
                    self.assertEqual(payload["model"], model)
                    if model in CLAUDE_MODELS:
                        self.assertEqual(req.full_url, "https://api.anthropic.com/v1/messages")
                        self.assertEqual(headers["x-api-key"], "offline-claude")
                        self.assertEqual(headers["anthropic-version"], "2023-06-01")
                        self.assertNotIn("authorization", headers)
                        if model == SONNET_55:
                            self.assertEqual(
                                payload["tool_choice"],
                                {"type": "auto", "disable_parallel_tool_use": True},
                            )
                            self.assertIn("call the case_record tool", payload["system"])
                        else:
                            self.assertEqual(payload["tool_choice"]["name"], "case_record")
                        clinical_policy, outline = payload["system"].split(
                            "\n\nOutput contract:", 1
                        )
                        self.assertIn('"affects_authorization"', outline)
                        contexts.append(
                            (
                                clinical_policy,
                                payload["messages"][0]["content"],
                                payload["tools"][0]["input_schema"],
                            )
                        )
                    else:
                        self.assertEqual(req.full_url, "https://api.openai.com/v1/responses")
                        self.assertEqual(headers["authorization"], "Bearer offline-gpt")
                        self.assertNotIn("x-api-key", headers)
                        contexts.append(
                            (
                                payload["instructions"],
                                payload["input"],
                                payload["text"]["format"]["schema"],
                            )
                        )
                self.assertEqual(contexts[0], contexts[1])
                result = json.loads((out / "dual/result.json").read_text())
                primary_result = json.loads((out / "single/result.json").read_text())
                self.assertEqual(primary_result["call_ids"], result["reader_call_ids"]["primary"])
                self.assertEqual(result["recommendation"]["status"], "APPROVE")
                self.assertEqual(result["reader_call_ids"], {"primary": [1], "verifier": [2]})
                self.assertEqual(
                    [result["provenance"][key] for key in ("primary_model", "verifier_model")],
                    models,
                )
                markup = re.sub(r"<[^>]+>", "", (out / "dual/report.html").read_text())
                self.assertTrue(f"Primary reader · {models[0]}" in markup)
                self.assertTrue(f"Independent verifier · {models[1]}" in markup)
                self.run_cli(out, *args)
                self.assertEqual(self.http.call_count, 2)
                status = json.loads((out / "run-status.json").read_text())
                trace = (out / status["trace_file"]).read_text()
                self.assertNotIn("offline-claude", trace)
                self.assertNotIn("offline-gpt", trace)
                events = map(json.loads, trace.splitlines())
                hits = [row for row in events if row["event"] == "api_cache_hit"]
                self.assertEqual([r["call_id"] for r in hits], [1, 2])
                for hit in hits:
                    self.assertIn("Required response schema", event_body(hit))

    def test_invalid_discrepancy_answer_goes_back_to_the_same_reader_once(self):
        draft = self.drafts[0]
        note = {
            "detail": "The billed service needs clarification.",
            "refs": draft["facts"]["cpt_codes"]["refs"],
        }
        for model, reply in (
            (FAST, response),
            (HAIKU, claude_response),
            (HAIKU_55, claude_response),
            (SONNET_55, claude_response),
        ):
            for second, expected in (
                ("no", "APPROVE"),
                ("yes", "MANUAL_REVIEW"),
                ("maybe", "MANUAL_REVIEW"),
            ):
                with self.subTest(model=model, second=second):
                    self.http.reset_mock()
                    self.http.side_effect = [
                        reply(
                            {**draft, "discrepancies": [{**note, "affects_authorization": answer}]}
                        )
                        for answer in ("billing_only", second)
                    ]
                    out = self.root / model / second
                    self.run_cli(out, "--mode", "single", "--primary-model", model)
                    self.assertEqual(self.http.call_count, 2)
                    correction = json.loads(self.http.call_args.args[0].data)
                    self.assertEqual(correction["model"], model)
                    if model in CLAUDE_MODELS:
                        feedback = correction["messages"][0]["content"]
                        schema = correction["tools"][0]["input_schema"]
                    else:
                        feedback = correction["input"]
                        schema = correction["text"]["format"]["schema"]
                    self.assertIn(
                        "discrepancies[0].affects_authorization is outside the allowed choices",
                        feedback,
                    )
                    self.assertIn("Answer yes or no", feedback)
                    item = schema["properties"]["discrepancies"]["items"]
                    self.assertEqual(
                        item["properties"]["affects_authorization"]["enum"], ["yes", "no"]
                    )
                    report = json.loads((out / "single/result.json").read_text())
                    self.assertEqual(report["recommendation"]["status"], expected)
                    self.assertEqual(
                        report.get("invalid_form_role"), "primary" if second == "maybe" else None
                    )

    def test_default_models_and_missing_verifier_key(self):
        self.keys.write_text("OPENAI_API_KEY=offline-gpt\n")
        out = self.root / "run"
        self.http.side_effect = [response(draft) for draft in self.drafts]
        self.run_cli(out)
        self.assertEqual(
            [json.loads(c.args[0].data)["model"] for c in self.http.call_args_list], [FAST, ADV]
        )
        with self.assertRaises(SystemExit):
            self.run_cli(out, "--mode", "compare", "--verifier-model", SONNET)
        self.assertIn("ANTHROPIC_API_KEY", (out / "dual/result.json").read_text())
        first = json.loads((out / "single/result.json").read_text())
        self.assertEqual(first["recommendation"]["status"], "APPROVE")
        self.assertEqual(self.http.call_count, 2)

    def test_skipped_verifier_needs_no_key(self):
        self.keys.write_text("ANTHROPIC_API_KEY=offline-claude\n")
        held = json.loads((EXAMPLE / "fixtures/referral-reading.json").read_text())["calls"][0][
            "assessment"
        ]
        self.http.return_value = claude_response(historical_form(held))
        out = self.root / "referral"
        self.run_cli(out, "--primary-model", HAIKU, inputs=EXAMPLE / "manual-review/input")
        result = json.loads((out / "dual/result.json").read_text())
        self.assertEqual(result["recommendation"]["status"], "MANUAL_REVIEW")
        self.assertIsNone(result["provenance"]["verifier_model"])
        self.http.assert_called_once()

    def test_claude_usage_failures_and_budget_share_the_ledger(self):
        db = self.root / "usage.sqlite"
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}

        def send(label, model=HAIKU, cap: float = 3):
            return api.call(db, "offline", cap, label, model, "Read", "Case", schema)

        self.http.side_effect = [
            claude_response({"ok": "wrong"}),
            claude_response({"ok": True}, name="wrong_tool"),
            claude_response({"ok": True}, stop="max_tokens", tokens=api.MAX_OUTPUT),
            claude_response({"ok": True}),
            claude_response({"ok": True}),
        ]
        with self.assertRaises(api.MalformedAssessment):
            send("packet/first")
        with self.assertRaises(api.MalformedAssessment):
            send("packet/first")
        with self.assertRaisesRegex(RuntimeError, "max_tokens"):
            send("packet/first")
        with self.assertRaisesRegex(ValueError, "Budget"):
            send("packet/blind-review", model=ADV, cap=0.00001)
        _, verifier_id = send("packet/blind-review")
        _, primary_id = send("packet/first")
        payloads = [json.loads(c.args[0].data) for c in self.http.call_args_list]
        self.assertIn("failed validation", payloads[1]["system"])
        self.assertNotIn("failed validation", payloads[-2]["system"])
        self.assertEqual(payloads[-2]["max_tokens"], api.MAX_OUTPUT)
        self.assertEqual(payloads[-1]["max_tokens"], 2 * api.MAX_OUTPUT)
        with closing(api.db_open(db)) as conn:
            calls, attempts = ledger(conn)
        self.assertEqual(attempts[verifier_id], [verifier_id])
        self.assertEqual(attempts[primary_id], [1, 2, 3, primary_id])
        self.assertEqual(calls[1]["input_tokens"], 119)
        self.assertAlmostEqual(calls[1]["usd"], (100 + 11 * 0.1 + 8 * 1.25 + 90 * 5) / 1e6)
        self.assertTrue(all(call["usd"] is not None for call in calls.values()))

    def test_unknown_model_fails_before_output_or_http(self):
        out = self.root / "bad-model"
        with self.assertRaises(SystemExit):
            self.run_cli(out, "--verifier-model", "unpriced-model")
        self.assertFalse(out.exists())
        self.http.assert_not_called()

    def test_sonnet_text_without_a_form_uses_one_correction(self):
        out = self.root / "missing-form"
        plain_text = {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "Reviewed."}],
            "usage": {"input_tokens": 100, "output_tokens": 10},
        }
        self.http.side_effect = [io.BytesIO(json.dumps(plain_text).encode()) for _ in range(2)]
        self.run_cli(out, "--mode", "single", "--primary-model", "sonnet-5.5")
        report = json.loads((out / "single/result.json").read_text())
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(report["invalid_form_role"], "primary")
        self.assertEqual(report["recommendation"]["status"], "MANUAL_REVIEW")

    def test_haiku_55_price_tier_applies_to_the_whole_request_and_reservation(self):
        db = self.root / "billing.sqlite"
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        replies = []
        # Provider input excludes the cached tokens; the tier includes them.
        for ordinary in (99_981, 99_982):
            reply = json.load(claude_response({"ok": True}))
            reply["usage"]["input_tokens"] = ordinary
            replies.append(io.BytesIO(json.dumps(reply).encode()))
        self.http.side_effect = replies
        for label in ("packet/first", "packet/blind-review"):
            api.call(db, "offline", 3, label, HAIKU_55, "Read", "a" * 100_000, schema)
        with closing(api.db_open(db)) as conn:
            calls, _ = ledger(conn)
        for entry, ordinary, factor in ((calls[1], 99_981, 1), (calls[2], 99_982, 5)):
            self.assertAlmostEqual(
                entry["usd"], (ordinary * 0.1 + 11 * 0.01 + 8 * 0.125 + 90 * 0.5) * factor / 1e6
            )
            self.assertAlmostEqual(
                entry["uncached_usd"], ((ordinary + 19) * 0.1 + 90 * 0.5) * factor / 1e6
            )
        with self.assertRaisesRegex(ValueError, "Budget"):
            api.call(db, "offline", 0.08, "other/first", HAIKU_55, "Read", "b" * 100_000, schema)
        self.assertEqual(self.http.call_count, 2)

    def test_legacy_and_versioned_claude_aliases(self):
        self.assertEqual(
            [ALIASES[key] for key in ("haiku", "sonnet", "haiku-5.5", "sonnet-5.5")],
            [HAIKU, SONNET, HAIKU_55, SONNET_55],
        )
        self.assertAlmostEqual(
            api.PRICES[SONNET_55].cost(119, 11, 8, 90),
            (100 * 2 + 11 * 0.1 + 8 * 2.5 + 90 * 10) / 1e6,
        )
