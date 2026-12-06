import contextlib
import io
import json
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from harel_review import api
from harel_review.usage import ledger, totals
from tests.helpers import response


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "usage.sqlite"
        transport = patch("urllib.request.urlopen")
        self.http = transport.start()
        self.addCleanup(transport.stop)

    def call(self, **overrides):
        opts = {
            "database": self.db,
            "key": "offline-test-key",
            "cap": 2,
            "label": "packet/first",
            "model": api.FAST,
            "instructions": "Extract.",
            "inputs": "A report.",
            "schema": {"properties": {"criteria": {}}},
        }
        return api.call(**{**opts, **overrides})

    def usage(self):
        with contextlib.closing(api.db_open(self.db)) as conn:
            return ledger(conn)

    def test_credential_precedence_and_missing_key(self):
        config = self.db.with_name("local.env")
        config.write_text("UNRELATED=value")
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": ""}),
            self.assertRaises(ValueError),
        ):
            api.api_key(config)
        config.write_text("OTHER=ignored\n OPENAI_API_KEY = 'file-value'\n")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "env-value"}):
            self.assertEqual(api.api_key(config), "env-value")
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            self.assertEqual(api.api_key(config), "file-value")
            with self.assertRaises(ValueError):
                api.api_key(None)

    def test_cache_reuse_and_metering(self):
        self.http.return_value = response({"confirmed": True})
        answer, call_id = self.call()
        self.assertEqual(answer, {"confirmed": True})
        self.assertEqual(self.call(label="packet/shared"), (answer, call_id))
        self.http.assert_called_once()
        payload = json.loads(self.http.call_args.args[0].data)
        self.assertFalse(payload["store"])
        self.assertEqual((payload["model"], payload["reasoning"]["effort"]), ("gpt-6-luna", "none"))
        self.assertEqual(payload["prompt_cache_options"], {"mode": "implicit", "ttl": "30m"})
        self.assertEqual(payload["service_tier"], "default")
        self.assertTrue(payload["text"]["format"]["strict"])
        calls, attempts = self.usage()
        billed = totals(calls, attempts[call_id])
        self.assertEqual(billed["total_tokens"], 124)
        self.assertEqual(billed["cached_input_tokens"], 20)
        self.assertEqual(billed["reasoning_tokens"], 4)
        self.assertEqual(billed["cache_write_tokens"], 0)
        usd = billed["usd"]
        uncached_usd = billed["uncached_usd"]
        assert usd is not None and uncached_usd is not None
        self.assertAlmostEqual(usd, (80 * 0.10 + 20 * 0.01 + 24 * 0.50) / 1e6)
        self.assertGreater(uncached_usd, usd)

    def test_commentary_is_separate_from_final_json(self):
        reply = json.loads(response({"ok": True}).read())
        final = reply["output"][0]
        final["phase"] = "final_answer"
        final["content"] = [
            {"type": "output_text", "text": '{"ok":'},
            {"type": "output_text", "text": "true}"},
        ]
        reply["output"].insert(
            0,
            {
                "type": "message",
                "phase": "commentary",
                "content": [{"type": "output_text", "text": "Checking the records."}],
            },
        )
        self.http.return_value = io.BytesIO(json.dumps(reply).encode())
        result, _ = self.call()
        self.assertEqual(result, {"ok": True})

    def test_unusable_model_answers_preserve_usage_and_explain_failure(self):
        for parts, expected in (
            ([], "no text"),
            ([{"type": "refusal", "refusal": "sensitive"}], "declined"),
            ([{"type": "output_text", "text": "sensitive"}], "invalid JSON"),
            ([{"type": "output_text", "text": "null"}], "not an object"),
        ):
            with self.subTest(expected=expected):
                reply = json.loads(response({}).read())
                reply["output"][0]["content"] = parts
                self.http.return_value = io.BytesIO(json.dumps(reply).encode())
                with self.assertRaisesRegex(RuntimeError, expected):
                    self.call()
                row = list(self.usage()[0].values())[-1]
                self.assertIsNotNone(row["usd"])
                self.assertIn(expected, row["error"])
                self.assertNotIn("sensitive", row["error"])

    def test_invalid_http_json_is_distinct_from_unusable_model_answer(self):
        self.http.return_value = io.BytesIO(b"<html>bad gateway</html>")
        with self.assertRaisesRegex(RuntimeError, "HTTP response body"):
            self.call()
        self.assertIsNone(next(iter(self.usage()[0].values()))["usd"])

    def test_sol_meters_cache_reads_writes_and_reserves_maximum(self):
        reply = json.loads(response({"ok": True}).read())
        reply["usage"]["input_tokens_details"] = {"cached_tokens": 20, "cache_write_tokens": 30}
        self.http.return_value = io.BytesIO(json.dumps(reply).encode())
        _, call_id = self.call(model=api.ADV)
        raw = self.http.call_args.args[0].data
        payload = json.loads(raw)
        self.assertEqual(
            (payload["model"], payload["reasoning"]["effort"]), ("gpt-6.2-sol", "medium")
        )
        calls, _ = self.usage()
        call = calls[call_id]
        self.assertEqual(call["cache_write_tokens"], 30)
        self.assertAlmostEqual(call["usd"], (50 * 2 + 20 * 0.1 + 30 * 2.5 + 24 * 10) / 1e6)
        self.assertAlmostEqual(
            call["reserved_usd"],
            ((len(raw) + 2048) * 2.5 + payload["max_output_tokens"] * 10) / 1e6,
        )

    def test_incomplete_metering_preserves_reservation(self):
        for details in (
            {"cached_tokens": 20},
            {"cached_tokens": 90, "cache_write_tokens": 11},
        ):
            with self.subTest(details=details):
                reply = json.loads(response({"ok": True}).read())
                reply["usage"]["input_tokens_details"] = details
                self.http.return_value = io.BytesIO(json.dumps(reply).encode())
                with self.assertRaises(RuntimeError):
                    self.call()
        calls, _ = self.usage()
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(r["usd"] is None and r["reserved_usd"] > 0 for r in calls.values()))

    def test_historical_rows_keep_original_cost_and_model(self):
        with contextlib.closing(api.db_open(self.db)) as con:
            con.execute(
                "INSERT INTO calls(label, model, reserved, measured, usage) VALUES(?, ?, ?, ?, ?)",
                (
                    "packet/first",
                    "retired-model",
                    0.01,
                    0.001,
                    json.dumps(
                        {
                            "input_tokens": 100,
                            "input_tokens_details": {"cached_tokens": 20},
                            "output_tokens": 24,
                        }
                    ),
                ),
            )
            con.commit()
        record = next(iter(self.usage()[0].values()))
        self.assertEqual(record["usd"], 0.001)
        self.assertEqual(record["cache_write_tokens"], 0)
        self.assertIsNone(record["uncached_usd"])

    def test_preflight_rejects_requests_over_budget_or_size(self):
        with self.assertRaisesRegex(ValueError, "Budget"):
            self.call(cap=0.00001)
        with self.assertRaisesRegex(ValueError, "size"):
            self.call(inputs="a" * 273000)
        self.http.assert_not_called()

    def test_explicit_resume_of_truncation_counts_both_attempts(self):
        self.http.side_effect = [
            response({}, status="incomplete", output_tokens=api.MAX_OUTPUT),
            response({"ok": True}),
        ]
        with self.assertRaisesRegex(RuntimeError, "Incomplete"):
            self.call()
        self.http.assert_called_once()
        _, recovered = self.call()
        raws = [json.loads(c.args[0].data) for c in self.http.call_args_list]
        self.assertGreater(raws[1]["max_output_tokens"], raws[0]["max_output_tokens"])
        calls, attempts = self.usage()
        self.assertEqual(len(attempts[recovered]), 2)
        self.assertEqual(totals(calls, attempts[recovered])["output_tokens"], api.MAX_OUTPUT + 24)

    def test_unmetered_network_failure_retains_the_budget_reservation(self):
        self.http.side_effect = TimeoutError("network unavailable")
        with self.assertRaisesRegex(RuntimeError, "TimeoutError"):
            self.call()
        calls, _ = self.usage()
        record = next(iter(calls.values()))
        self.assertIsNone(record["usd"])
        self.assertGreater(record["reserved_usd"], 0)
        self.assertAlmostEqual(
            totals(calls, calls)["unmetered_reserved_usd"], record["reserved_usd"]
        )
        with self.assertRaisesRegex(ValueError, "Budget"):
            self.call(cap=record["reserved_usd"])
        self.http.assert_called_once()

    def test_unstructured_http_error_preserves_status_and_reservation(self):
        error = HTTPError(
            "https://example.invalid",
            503,
            "unavailable",
            Message(),
            io.BytesIO(b"temporary outage"),
        )
        self.addCleanup(error.close)
        self.http.side_effect = error
        with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
            self.call()
        calls, _ = self.usage()
        self.assertIsNone(next(iter(calls.values()))["usd"])
        self.http.assert_called_once()

    def test_server_error_redacts_the_credential(self):
        self.http.side_effect = HTTPError(
            "https://example.invalid",
            403,
            "forbidden",
            Message(),
            io.BytesIO(b'{"error":{"code":"blocked","message":"offline-test-key was declined"}}'),
        )
        self.addCleanup(self.http.side_effect.close)
        with self.assertRaisesRegex(RuntimeError, "HTTP 403") as captured:
            self.call()
        self.assertNotIn("offline-test-key", str(captured.exception))
