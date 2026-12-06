import unittest
from copy import deepcopy

from harel_review.assess import publish
from harel_review.document_input import labeled_values
from tests.helpers import TEST_PASSAGES, supported_reading


class MeasurementCorrectionTests(unittest.TestCase):
    def decision(self, texts, value=68, field="fev1_percent", cited="e.pdf#1:3"):
        passages = {**TEST_PASSAGES, **{f"e.pdf#1:{i}": s for i, s in enumerate(texts, 3)}}
        first = supported_reading()
        first["facts"][field] = {"value": value, "refs": [cited]}
        return publish(first, passages, labeled_values(passages), 1, deepcopy(first), 2)

    def test_same_measurement_supports_increases_decreases_and_decimal_values(self):
        for field, test in [("fev1_percent", "Pre-BD FEV1"), ("dlco_percent", "DLCO")]:
            for old, new in [(62, 68), (68, 62), (41.2, 73.1)]:
                for texts in [
                    [f"{test} corrected from {old}% predicted to {new}% predicted."],
                    [f"Current {test} {new}% predicted replaces previous {old}% predicted."],
                    [
                        f"Current {test} {new}% predicted.",
                        f"Previous superseded result: {test} {old}% predicted.",
                    ],
                ]:
                    with self.subTest(field=field, texts=texts):
                        r = self.decision(texts, new, field)
                        self.assertEqual(r["recommendation"]["status"], "APPROVE")
                        self.assertEqual(set(r["labeled_values"][field]), {old, new})
                        self.assertTrue(
                            any(o["kind"] == "measurement_correction" for o in r["observations"])
                        )

    def test_ambiguous_or_unrelated_results_and_wrong_citations_refer(self):
        current = "Current pre-bronchodilator FEV1 68% predicted."
        prior = "Superseded pre-bronchodilator FEV1 62% predicted."
        for texts, value, ref in [
            ([current, "Prior pre-bronchodilator FEV1 62% predicted."], 68, 3),
            ([current, "Possibly superseded pre-bronchodilator FEV1 62% predicted."], 68, 3),
            (
                [current, "Another patient: superseded pre-bronchodilator FEV1 62% predicted."],
                68,
                3,
            ),
            ([current, prior, "An independent pre-bronchodilator FEV1 62% predicted."], 68, 3),
            ([current, prior, "Current pre-bronchodilator FEV1 77% predicted."], 68, 3),
            (["Current post-bronchodilator FEV1 68% predicted.", prior], 68, 3),
            (["Current DLCO 68% predicted.", prior], 68, 3),
            (["Current pre-bronchodilator FEV1 68% of baseline.", prior], 68, 3),
            ([current, prior], 62, 4),
            ([current, prior], 68, 4),
            ([current, "Patient: Second Patient.", prior], 68, 3),
        ]:
            with self.subTest(texts=texts, value=value, ref=ref):
                r = self.decision(texts, value, cited=f"e.pdf#1:{ref}")
                self.assertEqual(r["recommendation"]["status"], "MANUAL_REVIEW")
