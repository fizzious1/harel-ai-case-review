import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from harel_review import api
from harel_review.trace import event, packet_trace
from tests.helpers import response


class PacketTraceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "usage.sqlite"

    def send(self, label="p/first", **changes):
        options = {
            "database": self.db,
            "key": "placeholder-for-trace-test",
            "cap": 2,
            "label": label,
            "model": api.FAST,
            "instructions": "Check the source.",
            "inputs": "Source block.",
            "schema": {"properties": {"criteria": {}}},
        }
        return api.call(**{**options, **changes})

    def test_capture_exact_payload_and_final_response_across_cache_and_failure(self):
        path = self.root / "traces/run.jsonl"
        reply = json.loads(response({"finding": 42}).read())
        reply["output"].insert(0, {"type": "reasoning", "summary": ["private-test-content"]})
        with packet_trace(path, "p", "run"), patch("urllib.request.urlopen") as http:
            http.return_value = BytesIO(json.dumps(reply).encode())
            value, original = self.send()
            request = json.loads(http.call_args.args[0].data)
            with self.subTest("reuse cached response without credentials"):
                self.assertEqual(
                    self.send(key=lambda: self.fail("unexpected lookup")), (value, original)
                )
            http.side_effect = TimeoutError("offline")
            with self.assertRaisesRegex(RuntimeError, "TimeoutError"):
                self.send(label="p/revision", inputs="Correct the draft.")
            event("reader_check", checks=[{"field": "finding", "status": "passed"}])
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn("placeholder-for-trace-test", raw)
        self.assertNotIn("private-test-content", raw)
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([r["seq"] for r in rows], list(range(1, len(rows) + 1)))
        self.assertTrue(all(r["run_id"] == "run" and r["packet"] == "p" for r in rows))
        self.assertEqual(
            [row["event"] for row in rows],
            [
                "api_request",
                "api_response",
                "api_result",
                "api_cache_hit",
                "api_request",
                "api_error",
                "reader_check",
            ],
        )
        self.assertEqual(rows[0]["payload"], request)
        self.assertEqual(rows[1]["usage"], reply["usage"])
        self.assertEqual(rows[1]["final_messages"], [reply["output"][-1]])
        self.assertEqual(rows[2]["assessment"], value)
        self.assertEqual(rows[3]["call_id"], original)
        self.assertEqual(rows[3]["additional_usd"], 0)
        self.assertGreater(rows[5]["outstanding_reservation_usd"], 0)
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)

    def test_shape_validation_quarantines_a_bad_cache_entry_and_meters_recovery(self):
        schema = {
            "type": "object",
            "required": ["findings"],
            "additionalProperties": False,
            "properties": {
                "findings": {
                    "type": "array",
                    "items": {"anyOf": [{"$ref": "#/$defs/finding"}, {"type": "null"}]},
                }
            },
            "$defs": {"finding": {"type": "string", "enum": ["confirmed"]}},
        }
        good = {"findings": [None, "confirmed"]}
        bad = {"findings": [False]}
        trace_path = self.root / "traces" / "run.jsonl"
        with packet_trace(trace_path, "p", "run"), patch("urllib.request.urlopen") as http:
            http.side_effect = [response(bad), response(good), response(good)]
            with self.assertRaisesRegex(api.MalformedAssessment, r"findings\[0\]"):
                self.send(schema=schema)
            _, first = self.send(schema=schema)
            with closing(api.db_open(self.db)) as db:
                failed = db.execute("SELECT measured,result,error FROM calls WHERE id=1").fetchone()
                self.assertGreater(failed["measured"], 0)
                self.assertIsNone(failed["result"])
                self.assertIn("response schema", failed["error"])
                db.execute(
                    "UPDATE calls SET result=? WHERE id=?", (json.dumps({"legacy": True}), first)
                )
                db.commit()
            _, recovered = self.send(schema=schema)
            self.assertNotEqual(first, recovered)
            self.assertEqual(self.send(schema=schema), (good, recovered))
        self.assertEqual(http.call_count, 3)
        rows = [json.loads(line) for line in trace_path.read_text().splitlines()]
        rejected = next(r for r in rows if r["event"] == "api_cache_rejected")
        self.assertEqual(rejected["call_id"], first)
        for malformed in [{"findings": ["other"]}, {"findings": 1}, {"findings": [], "extra": 1}]:
            with self.subTest(malformed=malformed), self.assertRaises(api.MalformedAssessment):
                api.validate_shape(malformed, schema)

    def test_parallel_calls_share_one_budget_and_isolate_packet_traces(self):
        entered, resume = Event(), Event()

        def transport(*args, **kwargs):
            entered.set()
            self.assertTrue(resume.wait(timeout=5))
            return response({"finished": True})

        def packet(name):
            with packet_trace(self.root / "traces" / f"{name}.jsonl", name, name):
                return self.send(label=name + "/first", inputs=name, cap=0.004)

        with (
            patch("urllib.request.urlopen", side_effect=transport) as http,
            ThreadPoolExecutor(2) as pool,
        ):
            first = pool.submit(packet, "a")
            try:
                self.assertTrue(entered.wait(timeout=5))
                with self.assertRaisesRegex(ValueError, "Budget"):
                    pool.submit(packet, "b").result(timeout=5)
            finally:
                resume.set()
            self.assertEqual(first.result(timeout=5)[0], {"finished": True})
        self.assertEqual(http.call_count, 1)
        for name in ("a", "b"):
            rows = [
                json.loads(l)
                for l in (self.root / "traces" / f"{name}.jsonl").read_text().splitlines()
            ]
            self.assertTrue(
                all(r["packet"] == name and r["label"].startswith(name + "/") for r in rows)
            )
        self.assertEqual(rows[0]["event"], "api_request_blocked")
        with closing(api.db_open(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM calls").fetchone()[0], 1)
