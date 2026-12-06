import json
import re
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from example.replay import EXAMPLE, FIXTURES, build, main, read_json, replay
from harel_review.assess import VERSION
from harel_review.case_summary import _age_observations
from harel_review.evidence import source_quote
from harel_review.report import write_html_report
from harel_review.reviewer_view import marked_passage, rationale_html


class CaseReplayTests(unittest.TestCase):
    def test_readable_explanations_preserve_clinical_text_and_source_highlights(self):
        reason = "Dr. Chen noted SUVmax 4.2; CT and PET agree. No change to the target."
        self.assertEqual(
            rationale_html(reason),
            '<ul class="rationale-points">'
            "<li>Dr. Chen noted SUVmax 4.2;</li><li>CT and PET agree.</li>"
            "<li>No change to the target.</li></ul>",
        )
        source = "FINDINGS: LUNGS AND AIRWAYS: CT shows <5 mm."
        self.assertEqual(
            marked_passage(source, [(29, 31)]),
            '<strong class="source-heading">FINDINGS:</strong> '
            '<strong class="source-heading">LUNGS AND AIRWAYS:</strong> '
            "<mark>CT</mark> shows &lt;5 mm.",
        )
        self.assertEqual(marked_passage("DOB: ID: FEV1: 62%", []), "DOB: ID: FEV1: 62%")

    def test_default_command_opens_harel_and_referral_stays_separate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            args = ["--output-root", str(root)]
            with redirect_stdout(StringIO()) as stdout:
                main(args)
            report = root / "Harel-case.html"
            self.assertEqual(
                stdout.getvalue().splitlines(),
                ["Harel’s supplied case PA-2025-847291 · APPROVE", str(report)],
            )
            supplied = report.read_text(encoding="utf-8")
            self.assertIn('data-decision="APPROVE"', supplied)
            self.assertIn('href="output/dual/result.json"', supplied)
            self.assertFalse((root / "manual-review").exists())
            with redirect_stdout(StringIO()) as stdout:
                main([*args, "--referral"])
            referral = root / "manual-review/output/dual/report.html"
            self.assertEqual(
                stdout.getvalue().splitlines(),
                ["Synthetic referral example · MANUAL_REVIEW", str(referral)],
            )
            self.assertIn('data-decision="MANUAL_REVIEW"', referral.read_text(encoding="utf-8"))
            self.assertEqual(report.read_text(encoding="utf-8"), supplied)

    def test_report_tabs_use_packet_metadata_and_handle_intake_referrals(self):
        result = {
            **self.official,
            "case_id": "NEW<&",
            "request": {"procedure": "Alternate procedure"},
        }
        with TemporaryDirectory() as directory:
            report = Path(directory) / "report.html"

            def render():
                write_html_report(
                    report, result, EXAMPLE / "input", report.with_name("result.json")
                )
                return report.read_text(encoding="utf-8")

            markup = render()
            self.assertIn("NEW&lt;&amp;</span>", markup)
            self.assertIn("<h1>Alternate procedure</h1>", markup)
            self.assertNotIn('<span class="codes">CPT', markup)
            self.assertIn('aria-controls="view-clinical"', markup)
            self.assertIn('aria-controls="view-files"', markup)
            self.assertIn("url(data:font/woff2;base64,", markup)

            result = {
                "recommendation": {
                    "status": "MANUAL_REVIEW",
                    "reason": "Unreadable packet",
                    "refs": [],
                }
            }
            markup = render()
            self.assertIn("Review findings</button>", markup)
            self.assertIn("<h3>Unreadable packet</h3>", markup)
            self.assertNotIn('aria-controls="view-clinical"', markup)
            self.assertNotIn('<span class="case-number">', markup)

    @classmethod
    def setUpClass(cls):
        output = TemporaryDirectory()
        cls.addClassCleanup(output.cleanup)
        cls.root = Path(output.name)
        with patch(
            "urllib.request.urlopen", side_effect=AssertionError("Replays must run offline")
        ):
            cls.official, cls.referral = build(cls.root)

    def test_supplied_case_expected_fields_and_decision(self):
        result = self.official
        self.assertEqual(result["case_id"], "PA-2025-847291")
        self.assertEqual(
            result["patient"],
            {
                "name": "Margaret A. Johnson",
                "date_of_birth": "1952-03-15",
                "mrn": "847291",
            },
        )
        self.assertEqual(
            result["request"]["procedure"].casefold(), "robotic-assisted transbronchial lung biopsy"
        )
        self.assertEqual(result["request"]["cpt_codes"], ["31629", "31632", "77012"])
        self.assertEqual(
            set(result["request"]["diagnoses"]), {"R91.1", "F17.211", "J44.9", "Z77.22"}
        )
        self.assertEqual(result["request"]["requested_date"], "2025-12-10")
        self.assertEqual(result["request"]["physician"], "David Chen, MD")
        self.assertEqual(result["request"]["facility"], "UC Davis Medical Center, Sacramento, CA")
        summary = result["clinical_summary"]
        self.assertIn("right upper lobe", summary["finding"].lower())
        self.assertIn("spiculated", summary["morphology"])
        self.assertIn("18 x 15 mm", summary["nodule_size"])
        self.assertEqual(summary["lung_rads"], "4B")
        self.assertEqual(
            (summary["suv_max"], summary["fev1_percent"], summary["dlco_percent"]), (4.2, 62, 58)
        )
        self.assertRegex(summary["malignancy_risk"], r"(?i)Brock model:? 68%")
        self.assertRegex(summary["malignancy_risk"], r"(?i)Mayo Clinic model:? 71%")
        self.assertEqual(summary["coagulation_status"], "Normal")
        self.assertIn("lower pneumothorax risk", summary["procedure_rationale"])
        self.assertIn("COPD", summary["procedure_rationale"])
        self.assertRegex(summary["preprocedure_assessment"], r"EKG.*to be obtained")
        self.assertIn("anesthesia", summary["preprocedure_assessment"])
        self.assertEqual(result["recommendation"]["status"], "APPROVE")
        for criterion in result["criteria"].values():
            self.assertEqual(criterion["status"], "supported")
            self.assertIsNotNone(
                source_quote(criterion["quote"], criterion["refs"], result["passages"])
            )

    def test_verified_pet_and_separate_source_observations(self):
        result = self.official
        cited_pet = " ".join(result["passages"][ref] for ref in result["evidence"]["pet_ct"])
        self.assertEqual(result["clinical_summary"]["pet_ct"], cited_pet)
        self.assertIn("FDG-avid RUL nodule, SUVmax 4.2.", cited_pet)
        self.assertIn("No mediastinal or hilar lymph node uptake.", cited_pet)
        self.assertIn("No evidence of distant metastatic disease.", cited_pet)
        notes = result["observations"]
        age = next(note for note in notes if "Recorded age 72" in note["detail"])
        self.assertIn("age 73", age["detail"])
        self.assertEqual(len({ref.split("#")[0] for ref in age["refs"]}), 4)
        self.assertTrue(
            any("These measurements are compatible." in note["detail"] for note in notes)
        )
        self.assertTrue(any("request uses “segment 2.”" in note["detail"] for note in notes))
        self.assertTrue(all(ref in result["passages"] for note in notes for ref in note["refs"]))
        self.assertIn("FDG-avid", result["primary"]["facts"]["pet_ct"]["value"])

    def test_replay_provenance_and_exact_source_selection(self):
        result = self.official
        fixture = read_json(FIXTURES / "original-readings.json")
        self.assertEqual(result["call_ids"], [])
        self.assertEqual(result["provenance"]["type"], "recorded_replay")
        self.assertEqual(
            result["provenance"]["model_ids"], {"primary": "gpt-6-luna", "verifier": "gpt-6.2-sol"}
        )
        self.assertEqual(
            result["provenance"]["source_policy_version"], fixture["source_policy_version"]
        )
        self.assertEqual(result["policy_version"], VERSION)
        self.assertEqual(
            result["provenance"]["original_call_ids"],
            [call["original_call_id"] for call in fixture["calls"]],
        )
        self.assertEqual(result["reader_call_ids"], {"primary": [], "verifier": []})
        self.assertEqual([item["status"] for item in result["attachments"]], ["readable"] * 5)
        for role, stage in (("primary", "first"), ("verifier", "blind-review")):
            recorded = next(
                call for call in reversed(fixture["calls"]) if call["stage"].startswith(stage)
            )
            self.assertEqual(result[role]["facts"], recorded["assessment"]["facts"])
            for name, item in result[role]["criteria"].items():
                ref = recorded["assessment"]["criteria"][name]["quote_ref"]
                self.assertIn(ref, item["refs"])
                self.assertEqual(item["quote"], result["passages"][ref])

    def test_referral_cites_the_documented_hold(self):
        result = self.referral
        self.assertEqual(result["provenance"]["type"], "recorded_replay")
        self.assertEqual(result["recommendation"]["status"], "MANUAL_REVIEW")
        self.assertIsNone(result["verifier"])
        self.assertEqual(result["call_ids"], [])
        self.assertIn("blood.pdf#1:3", result["recommendation"]["refs"])
        self.assertIn(
            "anesthesia explicitly defers this biopsy", result["passages"]["blood.pdf#1:3"]
        )
        self.assertIn("anesthesia", result["recommendation"]["reason"].lower())

    def test_feedback_binds_to_snapshot_and_can_reference_uncited_evidence(self):
        folder = EXAMPLE / "manual-review/input"
        report = self.root / "feedback-preview.html"
        ref = "consult.pdf#1:4"

        def render(result, historical=False):
            write_html_report(
                report, result, folder, self.root / "result.json", historical=historical
            )
            html = report.read_text(encoding="utf-8")
            match = re.search(
                r'<script type="application/json" id="review-data">(.*?)</script>', html, re.DOTALL
            )
            assert match is not None, "Report is missing the review-data script"
            return json.loads(match[1])

        live = render(self.referral)
        finding = live["findings"][live["initial"]]
        self.assertEqual(finding["selected"], "blood.pdf#1:3")
        self.assertEqual(len(finding["recorded_reasons"]), 2)
        self.assertNotIn(ref, finding["refs"])
        self.assertEqual(live["sources"][ref]["text"], self.referral["passages"][ref])
        self.assertEqual(
            live["context"]["input_sha256"], self.referral["provenance"]["input_sha256"]
        )
        historic = render(self.referral, historical=True)
        self.assertEqual(historic["context"]["report_sha256"], live["context"]["report_sha256"])
        self.assertNotIn("url", historic["sources"][ref])
        extra = {"reason": "A second issue with identical citations.", "refs": finding["refs"]}
        revised = render(
            {**self.referral, "review_reasons": [*self.referral["review_reasons"], extra]}
        )
        self.assertIn("referral.2", revised["findings"])
        self.assertNotEqual(revised["context"]["report_sha256"], live["context"]["report_sha256"])

    def test_recorded_coagulation_must_follow_the_live_schema(self):
        fixture = read_json(FIXTURES / "original-readings.json")
        fixture["calls"][0]["assessment"]["facts"]["coagulation_status"]["value"] = (
            "Normal PT and INR."
        )
        with self.assertRaisesRegex(ValueError, "Invalid recording.*coagulation_status"):
            replay(EXAMPLE / "input", self.root, fixture)

    def test_replay_preserves_v42_discrepancies_and_rejects_unknown_choices(self):
        for referral in (False, True):
            fixture = read_json(
                FIXTURES / ("referral-reading.json" if referral else "original-readings.json")
            )
            folder = EXAMPLE / ("manual-review/input" if referral else "input")
            fixture["source_policy_version"] = "harel-evidence-v4.2"
            for call in fixture["calls"]:
                draft = call["assessment"]
                draft["discrepancies"] = [
                    {**note, "impact": ("context_only", "billing_only")[i % 2]}
                    for i, note in enumerate(draft["discrepancies"])
                ] + [
                    {**note, "impact": "affects_authorization"}
                    for note in draft.pop("material_conflicts")
                ]
            with self.subTest(referral=referral), TemporaryDirectory() as directory:
                result = replay(folder, Path(directory), fixture)
                self.assertEqual(
                    result["recommendation"]["status"], "MANUAL_REVIEW" if referral else "APPROVE"
                )
                for call, role in zip(fixture["calls"], ("primary", "verifier")):
                    reading = result[role]
                    for note in call["assessment"]["discrepancies"]:
                        material = note["impact"] == "affects_authorization"
                        self.assertIn(
                            {
                                "affects_authorization": "yes" if material else "no",
                                "detail": note["detail"],
                                "refs": note["refs"],
                            },
                            reading["material_conflicts" if material else "discrepancies"],
                        )
                fixture["calls"][0]["assessment"]["discrepancies"][0]["impact"] = "maybe"
                with self.assertRaisesRegex(ValueError, "Invalid recording.*impact"):
                    replay(folder, Path(directory), fixture)

    def test_rejects_modified_inputs_or_unmatched_curated_note(self):
        fixture = read_json(FIXTURES / "original-readings.json")
        with self.assertRaisesRegex(ValueError, "input files differ"):
            replay(EXAMPLE / "manual-review/input", self.root, fixture)
        with self.assertRaisesRegex(ValueError, "Source note no longer matches"):
            replay(
                EXAMPLE / "input",
                self.root,
                fixture,
                [{"detail": "An unverified observation", "excerpts": {"missing#1:1": "missing"}}],
            )

    def test_age_difference_across_a_birthday_is_expected(self):
        passages = {
            "a.pdf#1:1": "DOB: 1952-03-15 (Age: 72) Test Date: 2025-03-14",
            "b.pdf#1:1": "DOB: 1952-03-15 (Age: 73) Test Date: 2025-03-15",
            "c.pdf#1:1": "DOB: 1952-03-15 Test Date: 2025-03-16. Mother is a 92-year-old female.",
        }
        self.assertEqual(_age_observations(passages, "Sample Patient"), [])

    def test_replay_rejects_missing_independent_reader_or_unused_drafts(self):
        fixture = read_json(FIXTURES / "original-readings.json")
        incomplete = {**fixture, "calls": fixture["calls"][:-1]}
        with self.assertRaisesRegex(ValueError, "requires the recorded"):
            replay(EXAMPLE / "input", self.root, incomplete)
        surplus = {**fixture, "calls": fixture["calls"] + [fixture["calls"][-1]]}
        with self.assertRaisesRegex(ValueError, "additional reader call"):
            replay(EXAMPLE / "input", self.root, surplus)
