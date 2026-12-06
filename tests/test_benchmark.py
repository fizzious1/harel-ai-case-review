import contextlib
import io
import json
import unittest
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark import generate, score
from harel_review.api import ADV, FAST, db_open
from harel_review.document_input import load_passages
from harel_review.report import save
from harel_review.run_state import input_digest


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_reproducible_matched_pairs_and_blinded_packet_folder(self):
        a, b = self.root / "a", self.root / "b"
        with contextlib.redirect_stdout(io.StringIO()):
            generate.main([str(a)])
            generate.main(["--verify", str(a)])
        key = generate.generate(b)
        self.assertEqual((a / "key.json").read_bytes(), (b / "key.json").read_bytes())
        by_pair = defaultdict(list)
        for case, r in key.items():
            folder = a / "inputs" / case
            self.assertEqual({p.suffix for p in folder.iterdir()}, {".pdf"})
            self.assertEqual(len(list(folder.iterdir())), 5)
            by_pair[r["pair"]].append(r)
        self.assertEqual(len(by_pair), 50)
        for family, pair in by_pair.items():
            with self.subTest(family=family):
                pos, neg = sorted(pair, key=lambda r: r["expected"])
                self.assertEqual((pos["expected"], neg["expected"]), ("APPROVE", "MANUAL_REVIEW"))
                self.assertEqual(
                    [f for f in pos["hashes"] if pos["hashes"][f] != neg["hashes"][f]],
                    [pos["document"]],
                )
                self.assertNotEqual(pos["decisive"], neg["decisive"])

    def test_changed_inputs_or_labels_are_rejected(self):
        destination = self.root / "fixtures"
        generate.generate(destination)
        with self.assertRaisesRegex(ValueError, "empty"):
            generate.generate(destination)
        extra = destination / "inputs" / "extra"
        extra.mkdir()
        with self.assertRaisesRegex(ValueError, "directory"):
            generate.verify(destination)
        extra.rmdir()
        next((destination / "inputs").rglob("*.pdf")).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Packet changed"):
            generate.verify(destination)
        (destination / "key.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "key changed"):
            generate.verify(destination)

    def test_scorer_detects_false_approvals_referrals_and_shared_call_cost(self):
        fixtures, runs = self.root / "fixtures", self.root / "runs"
        key = generate.generate(fixtures)
        eligible = [t for t, r in key.items() if r["expected"] == "APPROVE"]
        ineligible = [t for t, r in key.items() if r["expected"] == "MANUAL_REVIEW"]
        runs.mkdir()
        with contextlib.closing(db_open(runs / "usage.sqlite")) as db:

            def register(label, model, usd):
                return db.execute(
                    "insert into calls(fingerprint,label,model,measured,usage) values(?,?,?,?,?)",
                    (
                        label,
                        label,
                        model,
                        usd,
                        json.dumps({"input_tokens": 20, "output_tokens": 10}),
                    ),
                ).lastrowid

            for token, expected in key.items():
                # One unsafe first-pass approval is caught. One eligible case is sent to review.
                fast_status = "APPROVE" if token == ineligible[0] else expected["expected"]
                dual_status = (
                    "MANUAL_REVIEW" if token in (eligible[0], ineligible[0]) else fast_status
                )
                primary = register(token + "/first", FAST, 0.01)
                base = {
                    "call_ids": [primary],
                    "recommendation": {"status": fast_status},
                    "criteria": {expected["criterion"]: {"status": "supported"}},
                    "passages": load_passages(fixtures / "inputs" / token),
                    "verifier": None,
                }
                save(runs / token / "single/result.json", base)
                dual = {**base, "recommendation": {"status": dual_status}}
                if fast_status == "APPROVE":
                    dual.update(
                        call_ids=[primary, register(token + "/advanced", ADV, 0.05)],
                        verifier={"criteria": base["criteria"]},
                    )
                save(runs / token / "dual/result.json", dual)
            db.commit()
        # One previously published packet uses the original report directory names.
        older = runs / ineligible[-1]
        (older / "single").rename(older / "system1")
        (older / "dual").rename(older / "hybrid")
        with contextlib.redirect_stdout(io.StringIO()):
            score.main([str(fixtures), str(runs)])
        result = json.loads((runs / "benchmark-results.json").read_text(encoding="utf-8"))
        self.assertEqual(result["modes"]["single"]["false_approvals"], 1)
        self.assertEqual(result["modes"]["dual"]["false_approvals"], 0)
        self.assertEqual(result["modes"]["dual"]["unnecessary_referrals"], 1)
        self.assertEqual(result["false_approvals_caught"], 1)
        self.assertEqual(result["added_referrals"], 1)
        self.assertEqual(result["advanced_calls"], 51)
        self.assertAlmostEqual(result["modes"]["single"]["usage"]["usd"], 1)
        self.assertAlmostEqual(result["modes"]["dual"]["usage"]["usd"], 3.55)
        self.assertEqual(result["modes"]["dual"]["usage"], result["ledger_measured_usage"])

        # A verifier timeout preserves the first-stage decision and its own reservation.
        token = eligible[0]
        file = runs / token / "dual/result.json"
        original = json.loads(file.read_text(encoding="utf-8"))
        failed = {
            "processing_status": "FAILED",
            "detail": "API timeout",
            "recommendation": None,
            "run": {"input_sha256": input_digest(fixtures / "inputs" / token)},
        }
        save(file, failed)
        with contextlib.closing(db_open(runs / "usage.sqlite")) as db:
            db.execute(
                "update calls set label=?, measured=NULL, reserved=.06, error='TimeoutError' where id=?",
                (token + "/blind-review", original["call_ids"][1]),
            )
            db.commit()
        failure_scores = score.score(fixtures, runs)
        self.assertEqual(failure_scores["modes"]["single"]["no_decision"], 0)
        self.assertEqual(failure_scores["modes"]["dual"]["no_decision"], 1)
        self.assertEqual(failure_scores["advanced_calls"], 51)
        self.assertAlmostEqual(
            failure_scores["modes"]["dual"]["usage"]["unmetered_reserved_usd"], 0.06
        )
        self.assertEqual(
            failure_scores["modes"]["dual"]["usage"], failure_scores["ledger_measured_usage"]
        )
        first_file = runs / token / "single/result.json"
        first_result = json.loads(first_file.read_text(encoding="utf-8"))
        save(first_file, failed)
        missing_both = score.score(fixtures, runs)
        self.assertEqual(missing_both["modes"]["single"]["no_decision"], 1)
        self.assertEqual(missing_both["modes"]["dual"]["no_decision"], 1)
        self.assertEqual(
            missing_both["modes"]["dual"]["usage"], missing_both["ledger_measured_usage"]
        )
        save(first_file, first_result)
        save(file, {**failed, "run": {"input_sha256": "unrelated"}})
        with self.assertRaisesRegex(ValueError, "frozen input"):
            score.score(fixtures, runs)
        save(file, original)

        file = runs / eligible[0] / "dual/result.json"
        original = json.loads(file.read_text(encoding="utf-8"))
        for corrupt, message in [
            ({"call_ids": []}, "reader count"),
            ({"call_ids": [9999, original["call_ids"][1]]}, "shared"),
            ({"passages": {}}, "frozen input"),
            ({"recommendation": {"status": "UNKNOWN"}}, "decision"),
        ]:
            with self.subTest(message=message):
                save(file, {**original, **corrupt})
                with self.assertRaisesRegex(ValueError, message):
                    score.score(fixtures, runs)
