"""Exercise the real two-reader routing with intentionally wrong extracted facts."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from harel_review import api
from harel_review.assess import assess, schema_for
from harel_review.evidence import obj
from tests.helpers import RECORDS, response, supported_reading, wire_reading


class CorrectionTests(TestCase):
    def test_independently_corrects_wrong_lung_rads_before_comparing_readers(self):
        records = dict(RECORDS)
        records["c.pdf#1"] += "\n\nLung-RADS Category: 4B."
        correct = supported_reading()
        correct["facts"]["lung_rads"] = {"value": "4B", "refs": ["c.pdf#1:3"]}
        wrong = deepcopy(correct)
        wrong["facts"]["lung_rads"]["value"] = "2"
        for drafts, expected, lengths in (
            ([wrong, correct, wrong, correct], "APPROVE", (2, 2)),
            ([wrong, wrong], "MANUAL_REVIEW", (2, 0)),
            ([correct, wrong, wrong], "MANUAL_REVIEW", (1, 2)),
        ):
            with self.subTest(expected=expected, lengths=lengths), TemporaryDirectory() as tmp:
                path = Path(tmp)
                model = Mock(side_effect=[(draft, i) for i, draft in enumerate(drafts, 1)])

                result = assess(
                    path,
                    path / "out",
                    "compare",
                    None,
                    None,
                    0,
                    reader=lambda _: records,
                    model_call=model,
                )["dual"]
                requests = [call.args for call in model.call_args_list]
                self.assertEqual(result["recommendation"]["status"], expected)
                self.assertEqual(tuple(map(len, result["reader_call_ids"].values())), lengths)
                self.assertEqual(len(requests), sum(lengths))
                if lengths[0] == 2:
                    self.assertIn("Python checker feedback", requests[1][6])
                    self.assertIn("lung_rads", requests[1][6])
                if lengths[1]:
                    sol = requests[lengths[0]]
                    self.assertEqual((requests[0][4], sol[4]), (api.FAST, api.ADV))
                    self.assertEqual(requests[0][6], sol[6])

    def test_diagnosis_form_repairs_or_refers_without_a_third_draft(self):
        records = {
            **RECORDS,
            "a.pdf#1": RECORDS["a.pdf#1"]
            + "\n\nICD-10 Diagnosis: R91.1 - Solitary pulmonary nodule",
        }
        valid = wire_reading(supported_reading())
        valid["facts"]["diagnoses"] = {"value": ["R91.1"], "refs": ["a.pdf#1:6"]}
        decorated = deepcopy(valid)
        decorated["facts"]["diagnoses"]["value"] = ["R91.1 - Solitary pulmonary nodule"]
        missing_code = deepcopy(valid)
        missing_code["facts"]["diagnoses"]["value"] = []
        for next_draft, decision, invalid_role in (
            (valid, "APPROVE", None),
            (decorated, "MANUAL_REVIEW", "verifier"),
            (missing_code, "MANUAL_REVIEW", None),
        ):
            with (
                self.subTest(decision=decision, invalid_role=invalid_role),
                TemporaryDirectory() as tmp,
            ):
                root = Path(tmp)
                with patch(
                    "urllib.request.urlopen",
                    side_effect=[response(valid), response(decorated), response(next_draft)],
                ) as http:
                    reports = assess(
                        root,
                        root / "out",
                        "compare",
                        root / "usage.sqlite",
                        "offline",
                        2,
                        reader=lambda _: records,
                    )
                self.assertEqual(http.call_count, 3)
                self.assertEqual(reports["single"]["recommendation"]["status"], "APPROVE")
                result = reports["dual"]
                self.assertEqual(result["recommendation"]["status"], decision)
                self.assertEqual(result.get("invalid_form_role"), invalid_role)
                self.assertEqual(result["reader_call_ids"], {"primary": [1], "verifier": [2, 3]})
                correction = http.call_args_list[-1].args[0].data.decode()
                self.assertIn("facts.diagnoses.value[0]", correction)
                if invalid_role:
                    self.assertIsNone(result["verifier"])
                    self.assertEqual(result["provenance"]["verifier_model"], api.ADV)
                    self.assertIn(
                        "Independent verifier form invalid",
                        (root / "out/dual/report.html").read_text(),
                    )

    def test_discrepancy_answer_controls_referral_and_preserves_the_note(self):
        for answer, decision in (("no", "APPROVE"), ("yes", "MANUAL_REVIEW")):
            with self.subTest(answer=answer), TemporaryDirectory() as tmp:
                root = Path(tmp)
                draft = wire_reading(supported_reading())
                item = {
                    "affects_authorization": answer,
                    "detail": "Source difference flagged by the reader.",
                    "refs": ["a.pdf#1:5", "b.pdf#1:2"],
                }
                draft["discrepancies"] = [item]
                with patch("urllib.request.urlopen", return_value=response(draft)):
                    result = assess(
                        root,
                        root / "out",
                        "single",
                        root / "usage.sqlite",
                        "offline",
                        1,
                        reader=lambda _: RECORDS,
                    )["single"]
                self.assertEqual(result["recommendation"]["status"], decision)
                self.assertEqual(
                    result["primary"]["discrepancies"], [item] if answer == "no" else []
                )
                self.assertEqual(
                    result["primary"]["material_conflicts"], [item] if answer == "yes" else []
                )

    def test_code_shape_fallback_preserves_unlisted_packets(self):
        schema = schema_for({"a.pdf#1:1": "record"})
        # Isolate the code field to exercise exactly the rule used when the parser found no choices.
        fact = schema["properties"]["facts"]["properties"]["diagnoses"]["properties"]["value"]
        for value in ([], ["J44.9"], ["S52.521A"]):
            api.validate_shape({"codes": value}, obj({"codes": fact}))
        for value in (["R91.1 - Solitary pulmonary nodule"], ["abdominal pain"], ["j44.9"]):
            with self.assertRaises(api.MalformedAssessment):
                api.validate_shape({"codes": value}, obj({"codes": fact}))

    def test_primary_result_survives_verifier_outage_in_compare_mode(self):
        import json

        from harel_review.run_state import review_packet

        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            packet, dest = path / "input", path / "run"
            packet.mkdir()
            dest.mkdir()

            def assessment(staging):
                with patch(
                    "harel_review.assess.call",
                    side_effect=[(supported_reading(), 1), RuntimeError("verifier unavailable")],
                ):
                    return assess(
                        packet, staging, "compare", None, None, 1, reader=lambda _: RECORDS
                    )

            with self.assertRaisesRegex(RuntimeError, "verifier unavailable"):
                review_packet(packet, dest, "compare", assessment)
            first, dual = [
                json.loads((dest / mode / "result.json").read_text(encoding="utf-8"))
                for mode in ("single", "dual")
            ]
            self.assertEqual(first["recommendation"]["status"], "APPROVE")
            self.assertIsNone(dual["recommendation"])
            self.assertEqual(dual["processing_status"], "FAILED")
