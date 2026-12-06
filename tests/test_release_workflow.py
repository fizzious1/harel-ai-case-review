import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from harel_review import cli
from harel_review.report import write_report
from harel_review.run_state import input_digest, publication_lock

EXAMPLE = Path(__file__).resolve().parents[1] / "example"


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.input = self.root / "case"
        shutil.copytree(EXAMPLE / "input", self.input)
        self.out = self.root / "review"
        self.record = json.loads((EXAMPLE / "output/dual/result.json").read_text(encoding="utf-8"))

    def run_cli(self, assessment, mode="dual", batch=None):
        source = ["--packets", str(batch)] if batch else ["--case", str(self.input)]
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "offline"}),
            patch.object(cli, "assess", side_effect=assessment),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()),
        ):
            cli.main([*source, "--mode", mode, "--budget", "1", "--output", str(self.out)])

    def completed(self, packet, staging, mode, database, key, budget, **models):
        modes = ("single", "dual") if mode == "compare" else (mode,)
        return {name: deepcopy(self.record) for name in modes}

    def read(self, path):
        return json.loads((self.out / path).read_text(encoding="utf-8"))

    def test_rerun_archives_reports_published_under_the_original_mode_names(self):
        self.run_cli(self.completed, "compare")
        previous = self.read("run-status.json")["id"]
        for current, old in (("single", "system1"), ("dual", "hybrid")):
            (self.out / current).rename(self.out / old)
        self.run_cli(self.completed, "single")
        self.assertEqual(self.read("run-status.json")["modes"], ["single"])
        for old in ("system1", "hybrid"):
            self.assertEqual(self.read(f"{old}/result.json")["processing_status"], "NOT_REQUESTED")
            self.assertEqual(
                self.read(f"history/{previous}/{old}/result.json")["run"]["id"], previous
            )

    def test_changed_input_failure_archives_approval_and_retry_can_succeed(self):
        self.run_cli(self.completed, "compare")
        prior = self.read("dual/result.json")
        self.assertEqual(prior["recommendation"]["status"], "APPROVE")
        (self.input / "new-addendum.pdf").write_bytes(b"new source contents")

        def fail(*args, **models):
            self.assertEqual(self.read("dual/result.json")["processing_status"], "PROCESSING")
            self.assertNotIn(
                'data-decision="APPROVE"',
                (self.out / "dual/report.html").read_text(encoding="utf-8"),
            )
            raise RuntimeError("model response unavailable")

        with self.assertRaises(SystemExit):
            self.run_cli(fail)
        failed = self.read("dual/result.json")
        self.assertIsNone(failed["recommendation"])
        self.assertEqual(failed["run"]["input_sha256"], input_digest(self.input))
        self.assertNotEqual(failed["run"]["input_sha256"], prior["run"]["input_sha256"])
        self.assertEqual(failed["processing_status"], "FAILED")
        self.assertEqual(self.read("single/result.json")["processing_status"], "NOT_REQUESTED")
        self.assertEqual(self.read("run-status.json")["state"], "FAILED")
        historic = self.out / "history" / prior["run"]["id"] / "dual"
        self.assertEqual(json.loads((historic / "result.json").read_text(encoding="utf-8")), prior)
        markup = (historic / "report.html").read_text(encoding="utf-8")
        self.assertIn("Historical report", markup)
        self.assertNotIn("#page=", markup)
        self.run_cli(self.completed)
        self.assertEqual(self.read("run-status.json")["state"], "COMPLETED")
        self.assertEqual(
            self.read("dual/result.json")["run"]["input_sha256"], failed["run"]["input_sha256"]
        )

    def test_same_input_failed_attempt_and_mutation_during_review_are_not_current(self):
        self.run_cli(self.completed)
        digest = self.read("run-status.json")["input_sha256"]
        with self.assertRaises(SystemExit):
            self.run_cli(RuntimeError("offline"))
        self.assertIsNone(self.read("dual/result.json")["recommendation"])
        self.assertEqual(self.read("run-status.json")["input_sha256"], digest)

        def change(*args, **models):
            (self.input / "extra.pdf").write_bytes(b"new revision")
            return self.completed(*args)

        with self.assertRaises(SystemExit):
            self.run_cli(change)
        self.assertIn("changed during", self.read("dual/result.json")["detail"])

    def test_batch_isolates_packet_failures_and_rejects_overlapping_publishers(self):
        batch = self.root / "batch"
        shutil.copytree(self.input, batch / "first")
        shutil.copytree(self.input, batch / "second")

        def mixed(packet, *args, **models):
            if packet.name == "first":
                raise ValueError("Unavailable verifier")
            with (
                self.assertRaisesRegex(RuntimeError, "lock"),
                publication_lock(self.out / packet.name),
            ):
                self.fail("overlapping publication lock")
            return self.completed(packet, *args)

        with self.assertRaises(SystemExit):
            self.run_cli(mixed, batch=batch)
        self.assertEqual(self.read("first/run-status.json")["state"], "FAILED")
        self.assertEqual(self.read("second/run-status.json")["state"], "COMPLETED")

    def test_report_places_blockers_and_notes_next_to_source_evidence(self):
        result = deepcopy(self.record)
        ref = next(iter(result["passages"]))
        result["recommendation"] = {
            "status": "MANUAL_REVIEW",
            "reason": "An active hold",
            "refs": [ref],
        }
        result["review_reasons"] = [{"reason": "An active <hold>", "refs": [ref]}]
        result["observations"] = [{"detail": "Age <difference>", "refs": [ref]}]
        result["provenance"] = {"description": "Controlled <example>"}
        write_report(self.out, result, self.input)
        markup = (self.out / "report.html").read_text(encoding="utf-8")
        self.assertLess(
            markup.index("An active &lt;hold&gt;"), markup.index("<h2>Authorization criteria")
        )
        for title in [
            "Preprocedure workup",
            "Age &lt;difference&gt;",
            "Controlled &lt;example&gt;",
        ]:
            self.assertIn(title, markup)
        blocker = markup.split("Reasons for manual review", 1)[1].split("</article>", 1)[0]
        self.assertIn("#page=", blocker)
        self.assertIn('data-ref="' + ref + '"', blocker)
        self.assertIn("Correct this finding", blocker)

    def test_code_comparison_links_each_value_and_preserves_real_differences(self):
        result = self.record
        field = "diagnoses"
        file = "01_Prior_Auth_Request_Form.pdf"
        refs = [file + "#1:21", file + "#1:22"]
        result["passages"].update(
            {refs[0]: "R91.1 - Solitary pulmonary nodule", refs[1]: "F17.211 - Nicotine dependence"}
        )
        result["labeled_values"][field] = {"R91.1": refs[:1], "F17.211": refs[1:]}
        result["primary"]["facts"][field] = {"value": ["F17.211", "R91.1"], "refs": refs}
        verifier = {"value": [result["passages"][r] for r in refs], "refs": refs}
        result["verifier"]["facts"][field] = verifier
        result["recommendation"] = {
            "status": "MANUAL_REVIEW",
            "reason": "Diagnosis check",
            "refs": refs,
        }
        result["review_reasons"] = [
            {
                "reason": "Labeled diagnoses values disagree or could not be reconciled.",
                "refs": refs,
            },
            {"reason": "Readers disagree on diagnoses.", "refs": refs[::-1]},
            {"reason": "A separate source check.", "refs": refs},
        ]

        def render():
            write_report(self.out, result, self.input)
            html = (self.out / "report.html").read_text(encoding="utf-8")
            data = json.loads(html.split('id="review-data">', 1)[1].split("</script>", 1)[0])
            return html, data["findings"]

        html, findings = render()
        finding = findings["referral.0"]
        self.assertEqual(len(finding["recorded_reasons"]), 2)
        self.assertIn("referral.2", findings)
        self.assertIn("Both readers marked all 4 clinical criteria supported.", html)
        self.assertEqual(finding["title"], "Discrepancy in recorded values")
        self.assertIn("Both readers listed the same 2 diagnosis codes", finding["detail"])
        for row, ref in zip(finding["comparison"]["rows"], refs):
            self.assertEqual(row[0]["refs"], [ref])
            self.assertEqual(row[0]["text"], row[1]["text"])
            start, end = finding["highlights"][ref][0]
            self.assertEqual(result["passages"][ref][start:end], row[2]["emphasis"])
        self.assertIn("<mark>Solitary pulmonary nodule</mark>", html)

        verifier["value"][0] = "Z77.22"
        html, findings = render()
        self.assertEqual(findings["referral.0"]["title"], finding["title"])
        self.assertIn("Compare the entries for diagnosis codes", findings["referral.0"]["detail"])
        self.assertNotIn("listed the same", findings["referral.0"]["detail"])
        self.assertIn("Z77.22", findings["referral.0"]["comparison"]["rows"][-1][1]["text"])
