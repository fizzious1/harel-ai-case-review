import csv
import hashlib
import io
import json
import unittest
import zipfile

from benchmark.history import ROOT, summary
from harel_review.api import PRICES, assessment_from_output


def records(archive, name):
    return [json.loads(line) for line in archive.read(name).splitlines()]


class MeasuredEvidenceTests(unittest.TestCase):
    def test_published_decisions_match_the_frozen_key_and_archived_workflows(self):
        key = json.loads((ROOT / "data/key.json").read_bytes())
        outcomes = list(
            csv.DictReader(io.StringIO((ROOT / "results/packet-outcomes.csv").read_text()))
        )
        worked = json.loads((ROOT / "results/worked-cases.json").read_bytes())
        with zipfile.ZipFile(ROOT / "results/evidence.zip") as archive:
            score = json.loads(archive.read("scores.json"))
            published = {row["case"]: row for row in records(archive, "decisions.jsonl")}
            workflows = {
                (r["case"], r["run_id"]): r for r in records(archive, "python-checks.jsonl")
            }
            replay = {r["packet"]: r for r in records(archive, "replay.jsonl")}
            attempts = {r["id"]: r for r in records(archive, "attempts.jsonl")}
        self.assertEqual(set(published), set(key))
        self.assertEqual(set(replay), set(key))
        self.assertEqual(len(outcomes), 100)
        self.assertEqual(score["modes"], worked["modes"])
        for row in outcomes:
            case = row["case"]
            delivery = published[case]
            self.assertEqual(row["expected"], key[case]["expected"])
            self.assertEqual(row["expected"], delivery["expected"])
            self.assertEqual(row["family"], key[case]["pair"])
            self.assertEqual(len(delivery["input_sha256"]), 64)
            for mode, column in (("system1", "luna"), ("hybrid", "luna_sol")):
                item = delivery[mode]
                self.assertEqual(replay[case]["live_run_id"], item["run_id"])
                self.assertEqual(replay[case]["modes"][mode], row[column])
                self.assertEqual(replay[case]["input_sha256"], delivery["input_sha256"])
                workflow = workflows[(case, item["run_id"])]
                self.assertTrue(workflow["published"])
                if item.get("recommendation") is None:
                    self.assertEqual(item["processing_status"], "FAILED")
                    self.assertEqual(row[column], "NO_RESULT")
                    continue
                self.assertEqual(item["recommendation"]["status"], row[column])
                self.assertEqual(
                    item["call_ids"],
                    item["reader_call_ids"]["primary"] + item["reader_call_ids"]["verifier"],
                )
                for i in item["call_ids"]:
                    self.assertTrue(attempts[i]["label"].startswith(case + "/"))
                    self.assertIsNone(attempts[i]["error"])
                event = next(
                    e for e in workflow["events"] if e["event"] == "decision" and e["mode"] == mode
                )
                self.assertEqual(event["recommendation"], item["recommendation"])
        for mode, column in (("system1", "luna"), ("hybrid", "luna_sol")):
            scored = score["modes"][mode]
            self.assertEqual(
                summary()[column],
                {
                    "correct": scored["correct"],
                    "false_approvals": scored["false_approvals"],
                    "eligible_referrals": scored["unnecessary_referrals"],
                    "missing": scored["no_decision"],
                },
            )

    def test_exact_requests_observable_responses_and_metered_usage(self):
        # The immutable artifact includes the v1.4.0 source manifest, provider replies and scores.
        evidence = ROOT / "results/evidence.zip"
        self.assertEqual(
            hashlib.sha256(evidence.read_bytes()).hexdigest(),
            "e10a91e4f34b4ef464865cd0ce9bec2c30107b25211de0c77d70fd11b09fa9b8",
        )
        with zipfile.ZipFile(evidence) as archive:
            protocol = json.loads(archive.read("protocol.json"))
            self.assertEqual(protocol["policy"], "harel-evidence-v4.0")
            self.assertEqual(
                protocol["fixture_key_sha256"],
                hashlib.sha256((ROOT / "data/key.json").read_bytes()).hexdigest(),
            )
            self.assertEqual(protocol["replay_packet_count"], 100)
            self.assertEqual(
                protocol["replay_sha256"], hashlib.sha256(archive.read("replay.jsonl")).hexdigest()
            )
            # The recorded run used this generator snapshot. The live generator is
            # independently checked against every original PDF hash in test_benchmark.
            for name, path in (
                ("benchmark/generate.py", ROOT / "results/fixture-generator-source.txt"),
                ("benchmark/data/key.json", ROOT / "data/key.json"),
                ("benchmark/data/pairs.tsv", ROOT / "data/pairs.tsv"),
            ):
                digest = protocol["source_sha256"][name]
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest, name)
            attempts = records(archive, "attempts.jsonl")
            worked = json.loads((ROOT / "results/worked-cases.json").read_bytes())
            self.assertEqual(len(attempts), worked["attempts"])
            self.assertEqual(len({r["id"] for r in attempts}), len(attempts))
            self.assertEqual(
                {r["request"] for r in attempts},
                {p for p in archive.namelist() if p.startswith("requests/")},
            )
            self.assertEqual(
                {r["response"] for r in attempts if r["response"]},
                {p for p in archive.namelist() if p.startswith("responses/")},
            )
            total = outstanding = 0
            for item in attempts:
                request_body = archive.read(item["request"])
                self.assertEqual(hashlib.sha256(request_body).hexdigest(), item["request_sha256"])
                payload = json.loads(request_body)
                self.assertEqual(payload["model"], item["model"])
                self.assertTrue(payload["input"])
                self.assertTrue(payload["instructions"])
                if not item["response"]:
                    self.assertTrue(item["error"])
                    self.assertIsNone(item["measured"])
                    outstanding += item["reserved"]
                    continue
                response_body = archive.read(item["response"])
                self.assertEqual(hashlib.sha256(response_body).hexdigest(), item["response_sha256"])
                response = json.loads(response_body)
                usage = response["usage"]
                self.assertEqual(usage, item["usage"])
                self.assertEqual(response["response_id"], item["response_id"])
                if item["error"] is None:
                    self.assertEqual(response["status"], "completed")
                    self.assertIn("facts", assessment_from_output(response["final_messages"]))
                details = usage["input_tokens_details"]
                cost = PRICES[item["model"]].cost(
                    usage["input_tokens"],
                    details["cached_tokens"],
                    details["cache_write_tokens"],
                    usage["output_tokens"],
                )
                self.assertAlmostEqual(cost, item["measured"])
                self.assertAlmostEqual(cost, response["measured_usd"])
                total += cost
            ledger = json.loads(archive.read("scores.json"))["ledger_measured_usage"]
            self.assertAlmostEqual(total, ledger["usd"])
            self.assertAlmostEqual(outstanding, ledger["unmetered_reserved_usd"])
