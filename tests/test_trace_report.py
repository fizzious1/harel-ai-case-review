import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from benchmark.trace_report import build
from harel_review.trace import event, packet_trace


class TraceViewerTests(TestCase):
    def test_offline_packet_workflow_and_raw_archive(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runs = root / "runs"
            packet = runs / "packet-7"
            trace = packet / "traces" / "run.jsonl"
            status = packet / "run-status.json"
            schema = {"type": "json_schema", "schema": {}}
            payload = {
                "instructions": "Read <script> safely.",
                "input": "source text",
                "model": "gpt-6-luna",
                "text": {"format": schema},
            }
            result = {
                "status": "APPROVE",
                "reason": "All four criteria have support.",
                "refs": ["p"],
            }
            issue = {"reason": "Check the original citation.", "refs": ["p"]}
            with packet_trace(trace, packet.name, "run"):
                event("packet_started", mode="compare")
                event(
                    "intake",
                    attachments=[
                        {
                            "filename": "record.pdf",
                            "status": "readable",
                            "page_count": 1,
                            "detail": "read",
                        }
                    ],
                    passages=1,
                )
                event(
                    "source_index",
                    passages={"p": "source text"},
                    labeled_values={},
                    document_roles={},
                )
                event(
                    "api_request",
                    label="packet-7/first",
                    model="gpt-6-luna",
                    call_id=1,
                    payload=payload,
                    reservation_usd=0.5,
                )
                event(
                    "api_response",
                    status="completed",
                    final_messages=[],
                    usage={},
                    elapsed_seconds=5,
                    measured_usd=0.05,
                    call_id=1,
                )
                event("api_result", assessment={"facts": {}}, call_id=1)
                event(
                    "reader_check",
                    reader="first",
                    draft=1,
                    checks=[
                        {
                            "field": "location",
                            "status": "failed",
                            "expected": "RUL",
                            "observed": "LUL",
                            "refs": ["p"],
                        }
                    ],
                    issues=[issue],
                )
                event("correction_requested", reader="first", issues=[issue])
                event("routing", run_sol=True, first_decision="APPROVE", reasons=[])
                event(
                    "api_cache_hit",
                    label="packet-7/blind-review",
                    model="test-verifier",
                    lookup_payload={**payload, "model": "test-verifier"},
                    assessment=result,
                    call_id=2,
                )
                event("reader_comparison", checks=[], issues=[])
                event("decision", mode="dual", recommendation=result, reader_call_ids={})
                event("packet_completed", modes={"single": "APPROVE", "dual": "APPROVE"})
            status.write_text(json.dumps({"id": "run", "state": "COMPLETED"}))
            (runs / "benchmark-results.json").write_text(
                json.dumps(
                    {
                        "rows": [{"case": packet.name, "expected": "APPROVE"}],
                    }
                )
            )
            dest = root / "viewer"
            bundle = root / "traces.zip"
            console = root / "batch.log"
            console.write_bytes(b"[packet-7] 001 packet_started\n")
            rows = build(runs, dest, archive=bundle, console=console)
            self.assertEqual((rows[0]["expected"], rows[0]["dual"]), ("APPROVE", "APPROVE"))
            self.assertEqual(
                (rows[0]["repairs"], rows[0]["api_requests"], rows[0]["sol_ran"]), (1, 1, True)
            )
            self.assertEqual((rows[0]["estimated_usd"], rows[0]["outstanding_usd"]), (0.05, 0))
            with (dest / "packet-summary.csv").open() as csvfile:
                self.assertEqual(next(csv.DictReader(csvfile))["packet"], packet.name)
            with ZipFile(bundle) as files:
                self.assertIsNone(files.testzip())
                self.assertEqual(files.read("benchmark-console.log"), console.read_bytes())
                self.assertIn("benchmark-console.log", files.read("index.html").decode())
                self.assertEqual(files.read("packets/1/run.jsonl"), trace.read_bytes())
                markup = files.read("packets/1/index.html").decode()
            self.assertIn("&lt;script&gt;", markup)
            self.assertNotIn("Read <script>", markup)
            for label in (
                "Primary reader",
                "Independent verifier",
                "Instructions",
                "Response received",
                "Field and criterion checks",
                "Structured feedback",
                "Exact final message content",
                "Python recorded a decision",
            ):
                self.assertIn(label, markup)
            with self.assertRaises(ValueError):
                build(runs, dest)
            status.write_text(json.dumps({"id": "run", "state": "PROCESSING"}))
            with self.assertRaisesRegex(ValueError, "still processing"):
                build(runs, root / "partial")
            self.assertFalse((root / "partial").exists())
