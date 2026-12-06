import unittest
from copy import deepcopy

from harel_review.document_input import labeled_values
from harel_review.fact_checks import fact_equivalent, source_fact_checks
from harel_review.source_checks import document_roles
from tests.helpers import TEST_PASSAGES, supported_reading


class SourceFactTests(unittest.TestCase):
    def issues(self, reading, passages):
        return source_fact_checks(
            reading, passages, labeled_values(passages), document_roles(passages)
        )[0]

    def test_full_name_and_explicit_conflicting_initials(self):
        reading = supported_reading()
        ref = "a.pdf#1:2"
        ps = {
            **TEST_PASSAGES,
            ref: "Patient: ELLIS, ROWAN A.",
            "d.pdf#1:3": "Patient: Rowan A.",
            "d.pdf#1:4": "Ellis | DOB: 1959-02-18",
        }
        reading["facts"]["name"] = {"value": "Rowan A. Ellis", "refs": [ref]}
        reading["patient_name_parts"] = {
            "given": "Rowan",
            "middle": "A.",
            "family": "Ellis",
            "verbatim": "ELLIS, ROWAN A.",
            "refs": [ref],
        }
        self.assertEqual(self.issues(reading, ps), [])
        changed = deepcopy(reading)
        changed["patient_name_parts"].update(given="Ellis", family="Rowan")
        self.assertTrue(any(i["field"] == "patient_name_parts" for i in self.issues(changed, ps)))
        ps["d.pdf#1:3"] = "Patient: Rowan B."
        reading["facts"]["name"]["value"] = "Rowan Ellis"
        self.assertTrue(
            any(i["field"] == "name" and i["kind"] == "material" for i in self.issues(reading, ps))
        )

    def test_missing_wrong_and_unrelated_references_for_explicit_facts(self):
        reading = supported_reading()
        img = "c.pdf#1:3"
        req = "a.pdf#1:6"
        ps = {
            **TEST_PASSAGES,
            img: "Lung-RADS Category: 4B. The index lesion measures 18 × 15 mm.",
            "b.pdf#1:4": "The PET-CT index nodule has SUVmax of 4.2.",
            req: "Provider Name: Dana Reed, MD. Facility: Oak Hospital. Date requested: 2030-01-02. Diagnosis: R91.1.",
        }
        facts = reading["facts"]
        documented = {
            "lung_rads": ("4B", img),
            "nodule_size": ("1.8 x 1.5 cm", img),
            "suv_max": (4.2, "b.pdf#1:4"),
            "physician": ("Dr. Dana Reed", req),
            "requested_date": ("2030-01-02", req),
            "facility": ("Oak Hospital", req),
            "diagnoses": (["R91.1"], req),
        }
        for field, (value, ref) in documented.items():
            facts[field] = {"value": value, "refs": [ref]}
        self.assertEqual(self.issues(reading, ps), [])
        for field in documented:
            with self.subTest(field=field):
                wrong = deepcopy(reading)
                wrong["facts"][field]["value"] = [] if field == "diagnoses" else None
                self.assertTrue(any(i["field"] == field for i in self.issues(wrong, ps)))
                wrong["facts"][field] = {"value": documented[field][0], "refs": ["a.pdf#1:2"]}
                self.assertTrue(any(i["field"] == field for i in self.issues(wrong, ps)))
        facts["lung_rads"]["value"] = "2"
        self.assertTrue(
            any(
                i["field"] == "lung_rads" and i["kind"] == "repairable"
                for i in self.issues(reading, ps)
            )
        )

    def test_procedure_citations_follow_field_despite_intervening_metadata(self):
        reading = supported_reading()
        ps = {
            **TEST_PASSAGES,
            "a.pdf#1:4": "Requested service: robotic transbronchial lung biopsy. Priority: Routine.",
        }
        self.assertEqual(self.issues(reading, ps), [])
        reading["facts"]["procedure"]["refs"] = ["a.pdf#1:1"]
        self.assertTrue(any(i["field"] == "procedure" for i in self.issues(reading, ps)))

    def test_multiple_lesion_values_require_evidence_for_the_selected_value(self):
        reading = supported_reading()
        ps = {
            **TEST_PASSAGES,
            "c.pdf#1:3": "The index nodule measures 18 by 15 mm.",
            "c.pdf#1:4": "The incidental left nodule measures 3 x 4 mm.",
        }
        reading["facts"]["nodule_size"] = {"value": "18 × 15 mm", "refs": ["c.pdf#1:3"]}
        self.assertEqual(self.issues(reading, ps), [])
        reading["facts"]["nodule_size"]["refs"] = ["c.pdf#1:4"]
        self.assertTrue(any(i["field"] == "nodule_size" for i in self.issues(reading, ps)))
        self.assertTrue(fact_equivalent("nodule_size", "18 × 15 mm", "1.8 by 1.5 cm"))
        self.assertFalse(fact_equivalent("nodule_size", "18 × 15 mm", "1.8 x 15 mm"))

    def test_unrelated_lobe_is_not_required_and_fabricated_values_are_rejected(self):
        reading = supported_reading()
        ps = {
            **TEST_PASSAGES,
            "c.pdf#1:3": "An incidental left lower lobe nodule measures 3 x 4 mm.",
        }
        self.assertEqual(self.issues(reading, ps), [])
        for field, value in (("nodule_size", "3 x 4 mm"), ("suv_max", 4), ("lung_rads", "2")):
            wrong = deepcopy(reading)
            wrong["facts"][field] = {"value": value, "refs": ["c.pdf#1:3"]}
            self.assertTrue(any(i["field"] == field for i in self.issues(wrong, ps)))
        ps["c.pdf#1:3"] = "The right upper lobe nodule measures 18 mm."
        reading["facts"]["nodule_size"] = {"value": "1.8 cm", "refs": ["c.pdf#1:3"]}
        self.assertEqual(self.issues(reading, ps), [])
