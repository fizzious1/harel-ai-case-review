import json
import unittest
from copy import deepcopy
from itertools import product
from pathlib import Path

from harel_review.assess import CRITERIA, publish
from harel_review.document_input import labeled_values
from harel_review.evidence import restore_quotes, source_quote
from tests.helpers import TEST_PASSAGES, supported_reading

REF = "b.pdf#1:2"
QUOTE = "The biopsy is recommended."
PASSAGES = {**TEST_PASSAGES, "ct.pdf#1:1": "A separate CT observation."}


def outcome(reading, labels=None, verifier=None):
    return publish(
        reading,
        PASSAGES,
        {**labeled_values(PASSAGES), **(labels or {})},
        1,
        verifier,
        2 if verifier else None,
    )["recommendation"]


class PolicyTests(unittest.TestCase):
    def test_coagulation_agreement_and_disagreement_use_structured_values(self):
        labels = labeled_values(PASSAGES)
        for first, second, published, decision in (
            ("Normal", "Normal", "Normal", "APPROVE"),
            ("Abnormal", "Abnormal", "Abnormal", "APPROVE"),
            ("Unknown", "Unknown", "Unknown", "APPROVE"),
            ("Abnormal", "Normal", "Unknown", "MANUAL_REVIEW"),
            ("Unknown", "Normal", "Unknown", "MANUAL_REVIEW"),
        ):
            with self.subTest(first=first, second=second):
                a, b = supported_reading(), supported_reading()
                for draft, value in ((a, first), (b, second)):
                    draft["facts"]["coagulation_status"] = {
                        "value": value,
                        "refs": [] if value == "Unknown" else ["d.pdf#1:2"],
                    }
                result = publish(a, PASSAGES, labels, 1, b, 2)
                self.assertEqual(result["recommendation"]["status"], decision)
                self.assertEqual(result["clinical_summary"]["coagulation_status"], published)
                if first != second:
                    self.assertIn("coagulation status", result["recommendation"]["reason"])
                    self.assertIn("d.pdf#1:2", result["recommendation"]["refs"])

    def test_known_coagulation_status_requires_a_laboratory_citation(self):
        reading = supported_reading()
        reading["facts"]["coagulation_status"] = {"value": "Normal", "refs": [REF]}
        self.assertEqual(outcome(reading)["status"], "MANUAL_REVIEW")

    def test_all_81_criterion_combinations(self):
        for states in product(("supported", "insufficient", "conflicting"), repeat=len(CRITERIA)):
            with self.subTest(states=states):
                reading = supported_reading()
                for key, state in zip(CRITERIA, states):
                    reading["criteria"][key]["status"] = state
                expected = "APPROVE" if all(s == "supported" for s in states) else "MANUAL_REVIEW"
                self.assertEqual(outcome(reading)["status"], expected)

    def test_every_decision_signal_requires_valid_evidence_and_agreement(self):
        variants = [
            ("signals", "imaged_lobe", "value", "unknown"),
            ("signals", "requested_lobe", "value", "LUL"),
            ("signals", "test_applicability", "value", "other_or_control"),
            ("signals", "procedural_hold", "value", "active"),
            ("signals", "sampling_plan", "value", "deferred_or_withdrawn"),
            ("signals", "procedure_fit", "value", "unsuitable"),
            ("signals", "target_identity", "value", "different_lesion"),
            ("signals", "procedural_hold", "refs", []),
            ("signals", "procedure_fit", "refs", ["unknown"]),
            ("criteria", "suspicious_nodule", "refs", ["ct.pdf#1:1"]),
            ("criteria", "suspicious_nodule", "refs", ["unknown"]),
            ("criteria", "suspicious_nodule", "reason", " "),
            ("criteria", "suspicious_nodule", "quote", ""),
            ("facts", "tissue_recommendation", "value", None),
            ("facts", "tissue_recommendation", "refs", []),
        ]
        for group, key, field, value in variants:
            with self.subTest(group=group, key=key, field=field, value=value):
                reading = supported_reading()
                reading[group][key][field] = value
                self.assertEqual(outcome(reading)["status"], "MANUAL_REVIEW")

    def test_material_conflict_and_mismatched_lesion_ids_block(self):
        reading = supported_reading()
        reading["discrepancies"] = [{"detail": "Incidental difference.", "refs": [REF]}]
        self.assertEqual(outcome(reading)["status"], "APPROVE")
        reading["material_conflicts"] = [{"detail": "Competing targets.", "refs": list(PASSAGES)}]
        self.assertIn("Competing targets", outcome(reading)["reason"])
        reading["material_conflicts"].clear()
        reading["lesion_labels"]["imaging"] = "B"
        self.assertEqual(outcome(reading)["status"], "MANUAL_REVIEW")

    def test_verifier_must_agree_on_decisive_labels_and_facts(self):
        reading = supported_reading()
        other = deepcopy(reading)
        other["lesion_labels"]["request"] = " a "
        self.assertEqual(outcome(reading, verifier=other)["status"], "APPROVE")
        other["lesion_labels"]["request"] = None
        self.assertIn("identifier", outcome(reading, verifier=other)["reason"])
        other = deepcopy(reading)
        other["facts"]["dlco_percent"] = {"value": 61, "refs": [REF]}
        self.assertIn("dlco_percent", outcome(reading, verifier=other)["reason"])

    def test_labeled_values_require_matching_codes_and_unambiguous_numeric_values(self):
        reading = supported_reading()
        reading["facts"]["cpt_codes"] = {"value": ["31629"], "refs": ["a.pdf#1:5"]}
        reading["facts"]["fev1_percent"] = {"value": 68, "refs": [REF]}
        labels = {"mrn": {}, "cpt_codes": {"31629": ["a.pdf#1:5"]}, "fev1_percent": {68: [REF]}}
        self.assertEqual(outcome(reading, labels)["status"], "APPROVE")
        for field, mismatch in [
            ("cpt_codes", {"31628": [REF]}),
            ("fev1_percent", {69: [REF]}),
            ("fev1_percent", {68: [REF], 40: [REF]}),
        ]:
            with self.subTest(field=field, mismatch=mismatch):
                self.assertEqual(
                    outcome(reading, {**labels, field: mismatch})["status"],
                    "MANUAL_REVIEW",
                )

    def test_same_generic_quote_cannot_establish_four_criteria(self):
        reading = supported_reading(REF, QUOTE)
        outcome = publish(reading, {REF: QUOTE}, {}, 1, deepcopy(reading), 2)
        self.assertEqual(outcome["recommendation"]["status"], "MANUAL_REVIEW")
        self.assertTrue(any("imaging" in r["reason"] for r in outcome["review_reasons"]))
        reading = supported_reading()
        reading["criteria"]["preliminary_tests"]["refs"] = ["d.pdf#1:2", "e.pdf#1:1"]
        self.assertIn("pft finding", publish(reading, PASSAGES, {}, 1)["recommendation"]["reason"])
        for field, quote in [
            ("tissue_sampling", "biopsy"),
            ("suspicious_nodule", "nodule"),
            ("procedure_fit", "The airway"),
        ]:
            with self.subTest(field=field):
                reading = supported_reading()
                reading["criteria"][field]["quote"] = quote
                self.assertEqual(
                    publish(reading, PASSAGES, {}, 1)["recommendation"]["status"], "MANUAL_REVIEW"
                )

    def test_sample_request_codes_table_and_reader_identity(self):
        path = Path(__file__).resolve().parents[1] / "example/output/dual/result.json"
        sample = json.loads(path.read_text(encoding="utf-8"))
        p, v, passages = sample["primary"], sample["verifier"], sample["passages"]
        labels = labeled_values(passages)
        self.assertEqual(set(labels["cpt_codes"]), {"31629", "31632", "77012"})
        self.assertEqual(set(labels["fev1_percent"]), {62})
        self.assertEqual(
            publish(p, passages, labels, 1, v, 2)["recommendation"]["status"], "APPROVE"
        )
        for field, value in [
            ("cpt_codes", ["31629", "99999"]),
            ("date_of_birth", "1970-06-21"),
            ("name", None),
            ("procedure", None),
            ("procedure", "CT-guided needle biopsy"),
        ]:
            with self.subTest(field=field, value=value):
                changed = deepcopy(p)
                changed["facts"][field]["value"] = value
                result = publish(changed, passages, labels, 1, v, 2)
                self.assertEqual(result["recommendation"]["status"], "MANUAL_REVIEW")
                self.assertTrue(
                    any(field in reason["reason"] for reason in result["review_reasons"])
                )

    def test_scope_requires_robot_assisted_bronchoscopic_sampling(self):
        for service, expected in [
            ("Cataract extraction", "MANUAL_REVIEW"),
            ("Robotic bronchoscopy for airway inspection", "MANUAL_REVIEW"),
            ("Robot-assisted navigational bronchoscopy for tissue acquisition", "APPROVE"),
        ]:
            with self.subTest(service=service):
                reading = supported_reading()
                ps = {**PASSAGES, "a.pdf#1:4": "Requested service: " + service + "."}
                reading["facts"]["procedure"] = {"value": service, "refs": ["a.pdf#1:4"]}
                report = publish(reading, ps, labeled_values(ps), 1, deepcopy(reading), 2)
                self.assertEqual(report["recommendation"]["status"], expected)

    def test_conflicting_patient_header_cannot_be_overruled_by_reader_agreement(self):
        path = Path(__file__).resolve().parents[1] / "example/output/dual/result.json"
        sample = json.loads(path.read_text(encoding="utf-8"))
        ps = sample["passages"].copy()
        ((ref, original),) = [
            (r, text)
            for r, text in ps.items()
            if r.startswith("04_Laboratory_Results.pdf#1:") and text.startswith("Patient: ")
        ]
        self.assertIn("Patient: JOHNSON, MARGARET A.", original)
        for name, expected in [("JOHNSON, MARGARET", "APPROVE"), ("Taylor Smith", "MANUAL_REVIEW")]:
            with self.subTest(patient=name):
                ps[ref] = original.replace("Patient: JOHNSON, MARGARET A.", "Patient: " + name, 1)
                report = publish(
                    sample["primary"], ps, labeled_values(ps), 1, sample["verifier"], 2
                )
                self.assertEqual(report["recommendation"]["status"], expected)
                if expected == "MANUAL_REVIEW":
                    self.assertIn(ref, report["recommendation"]["refs"])

    def test_request_codes_cross_pages_and_exclude_other_document_roles(self):
        ps = {
            "combined.pdf#1:1": "Request form. Requested service: robotic transbronchial lung biopsy.",
            "combined.pdf#1:2": "CPT codes: 31629 - Bronchoscopy with biopsy",
            "combined.pdf#2:1": "31632 - additional lobe. 77012 - CT guidance. Diagnosis: R91.1.",
            "combined.pdf#3:1": "Pulmonology note. Patient: Rowan Ellis. Historical CPT 99999.",
        }
        codes = labeled_values(ps)["cpt_codes"]
        self.assertEqual(set(codes), {"31629", "31632", "77012"})
        self.assertEqual(codes["77012"], ["combined.pdf#2:1"])

    def test_both_readers_cannot_invent_a_code_or_dob_without_source_support(self):
        first = supported_reading()
        second = deepcopy(first)
        ps = dict(PASSAGES)
        ps["a.pdf#1:5"] = "Insurance information is pending."
        ps["b.pdf#1:4"] = "Prior service: CPT 31629."
        ps["a.pdf#1:3"] = "DOB: not documented."
        labels = labeled_values(ps)
        self.assertFalse(labels["cpt_codes"])
        self.assertFalse(labels["date_of_birth"])
        decision = publish(first, ps, labels, 1, second, 2)
        reasons = decision["recommendation"]["reason"]
        self.assertIn("Documented cpt_codes", reasons)
        self.assertIn("Documented date_of_birth", reasons)
        self.assertEqual(decision["recommendation"]["status"], "MANUAL_REVIEW")

    def test_blocking_evidence_reaches_the_recommendation(self):
        first, second = supported_reading(), supported_reading()
        new_ref = "addendum.pdf#1:1"
        ps = {**PASSAGES, new_ref: "The requested procedure must be deferred."}
        second["signals"]["procedural_hold"] = {"value": "active", "refs": [new_ref]}
        second["material_conflicts"] = [
            {"detail": "An addendum defers the procedure.", "refs": [new_ref]}
        ]
        result = publish(first, ps, {}, 1, second, 2)
        self.assertIn(new_ref, result["recommendation"]["refs"])
        reason = next(r for r in result["review_reasons"] if "addendum" in r["reason"])
        self.assertEqual(reason["refs"], [new_ref])

    def test_article_restoration_preserves_source_scope_and_original_reading(self):
        reading = supported_reading(REF, "the biopsy is recommended.")
        repaired, edits = restore_quotes(reading, PASSAGES)
        self.assertEqual(len(edits), len(CRITERIA))
        self.assertEqual(
            outcome(repaired)["status"], "MANUAL_REVIEW"
        )  # A single consultation quote cannot establish every criterion.
        self.assertNotEqual(repaired, reading)
        for quote in (
            "the biopsy is NOT recommended.",
            "",
            "the ",
            "the BIOPSY is recommended.",
        ):
            with self.subTest(quote=quote):
                self.assertIsNone(source_quote(quote, [REF], PASSAGES, True))
        self.assertIsNone(
            source_quote("the biopsy is recommended.", ["ct.pdf#1:1"], PASSAGES, True)
        )
        self.assertIsNone(
            source_quote("the biopsy is recommended.", [REF], {REF: "Header. " + QUOTE}, True)
        )
        self.assertIsNone(source_quote("the biopsy is recommended.", [REF], PASSAGES, False))

    def test_ascii_quote_wrapper_restores_only_exact_text_in_a_cited_passage(self):
        text = "The specimen result is satisfactory; no active hold. Dose 10 mg."
        passages = {REF: text, "unrelated.pdf#1:1": "Dose 20 mg."}
        quote = '"Dose 10 mg."'
        reading = supported_reading(REF, quote)
        reading["criteria"]["procedure_fit"]["quote"] = '"no active hold."'
        restored, changes = restore_quotes(reading, passages)
        self.assertEqual(restored["criteria"]["procedure_fit"]["quote"], "no active hold.")
        self.assertEqual(restored["criteria"]["tissue_sampling"]["quote"], "Dose 10 mg.")
        self.assertEqual(len(changes), len(CRITERIA))
        self.assertEqual(reading["criteria"]["tissue_sampling"]["quote"], quote)
        for invalid in (
            '"Dose 20 mg."',
            '"Dose 10 g."',
            '"Dose 1 mg."',
            '"active hold absent."',
            '"no active hold.',
            'no active hold."',
            "“Dose 10 mg.”",
            '"the specimen result is satisfactory"',
            '""Dose 10 mg.""',
        ):
            with self.subTest(invalid=invalid):
                original = supported_reading(REF, invalid)
                repaired, edits = restore_quotes(original, passages)
                self.assertEqual(edits, [])
                self.assertEqual(repaired, original)
