import contextlib
import io
import json
import os
import runpy
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pypdf import PdfWriter

from benchmark.generate import write_pdf
from harel_review import api, cli
from harel_review.assess import assess, schema_for
from harel_review.document_input import InputNeedsReview, labeled_values, load_passages
from tests.helpers import RECORDS, response, supported_reading, wire_reading


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.input = self.root / "input"
        self.input.mkdir()

    def test_cli_renamed_packet_to_html_and_json_with_blind_review(self):
        packet = self.input
        for page, text in RECORDS.items():
            title, *blocks = text.split("\n\n")
            write_pdf(packet / page.split("#")[0], title, "", blocks)
        reading = supported_reading()
        # Physical layout keeps the synthetic heading separate from the evidence blocks.
        text = next(iter(reading["criteria"].values()))["quote"]
        args = [
            "harel_review",
            "--case",
            str(packet),
            "--budget",
            "2",
            "--output",
            str(self.root / "review"),
        ]
        with (
            patch.object(sys, "argv", args),
            patch.dict(os.environ, {"OPENAI_API_KEY": "offline"}),
            contextlib.redirect_stdout(io.StringIO()),
            patch(
                "urllib.request.urlopen",
                side_effect=[response(wire_reading(reading)), response(wire_reading(reading))],
            ) as transport,
        ):
            runpy.run_module("harel_review", run_name="__main__")
        self.assertEqual(transport.call_count, 2)
        fast, advanced = [json.loads(c.args[0].data) for c in transport.call_args_list]
        self.assertEqual((fast["model"], advanced["model"]), (api.FAST, api.ADV))
        self.assertEqual(fast["input"], advanced["input"])
        self.assertEqual(fast["instructions"], advanced["instructions"])
        self.assertNotIn("previous_response_id", advanced)
        self.assertNotIn("expected", advanced["input"])
        self.assertNotIn("Evidence from the signed note", advanced["input"])
        self.assertIn(text, advanced["input"])
        dest = self.root / "review/dual"
        result = json.loads((dest / "result.json").read_text(encoding="utf-8"))
        markup = (dest / "report.html").read_text(encoding="utf-8")
        self.assertEqual(result["recommendation"]["status"], "APPROVE")
        self.assertIn('data-decision="APPROVE"', markup)
        self.assertIn("#page=1", markup)
        self.assertEqual(result["call_ids"], [1, 2])
        self.assertEqual(result["provenance"]["type"], "model_workflow")
        self.assertEqual(result["provenance"]["primary_model"], api.FAST)
        self.assertEqual(result["provenance"]["verifier_model"], api.ADV)
        self.assertEqual(result["primary"]["criteria"], result["verifier"]["criteria"])

    def test_packet_schema_only_offers_real_passage_ids(self):
        passages = {"form.pdf#1:2": "Requesting physician: Jane Doe"}
        schema = schema_for(passages)
        self.assertEqual(schema["$defs"]["passage_id"]["enum"], list(passages))
        props = schema["properties"]
        for item in (
            props["facts"]["properties"]["physician"],
            props["criteria"]["properties"]["procedure_fit"],
            props["signals"]["properties"]["target_identity"],
            props["discrepancies"]["items"],
        ):
            self.assertEqual(item["properties"]["refs"]["items"], {"$ref": "#/$defs/passage_id"})
        self.assertNotIn("$defs", schema_for({str(n): "" for n in range(251)}))

    def test_uncited_or_missing_selected_passage_cannot_support_approval(self):
        for ref in ("nonexistent.pdf#1:1", "b.pdf#1:2", None):
            reading = supported_reading()
            item = reading["criteria"]["suspicious_nodule"]
            item.pop("quote")
            item["quote_ref"] = ref
            with (
                self.subTest(ref=ref),
                patch("harel_review.assess.call", return_value=(reading, 1)) as call,
            ):
                result = assess(
                    self.input,
                    self.root / "refcheck",
                    "dual",
                    None,
                    None,
                    1,
                    reader=lambda _: RECORDS,
                )
                self.assertEqual(result["dual"]["recommendation"]["status"], "MANUAL_REVIEW")
                self.assertEqual(result["dual"]["criteria"]["suspicious_nodule"]["quote"], "")
                self.assertEqual(call.call_count, 2)
                self.assertIn("Python checker feedback", call.call_args.args[6])

    def test_malformed_final_message_retries_once_with_separate_metering(self):
        def malformed():
            data = json.loads(response({}).read())
            data["output"][0]["content"][0]["text"] = "{"
            return io.BytesIO(json.dumps(data).encode())

        db = self.root / "usage.sqlite"
        with patch(
            "urllib.request.urlopen",
            side_effect=[malformed(), response(wire_reading(supported_reading()))],
        ) as http:
            results = assess(
                self.input,
                self.root / "reports",
                "single",
                db,
                "test",
                1,
                reader=lambda _: RECORDS,
            )
        self.assertEqual(http.call_count, 2)
        self.assertEqual(results["single"]["call_ids"], [1, 2])
        with contextlib.closing(api.db_open(db)) as conn:
            rows = conn.execute("SELECT measured, error FROM calls ORDER BY id").fetchall()
        self.assertTrue(all(r["measured"] > 0 for r in rows))
        self.assertIn("invalid JSON", rows[0]["error"])
        self.assertIsNone(rows[1]["error"])
        with patch("urllib.request.urlopen", side_effect=[malformed(), malformed()]) as http:
            result = assess(
                self.input,
                self.root / "failure",
                "dual",
                self.root / "other.sqlite",
                "test",
                1,
                reader=lambda _: RECORDS,
            )["dual"]
        self.assertEqual(http.call_count, 2)
        self.assertEqual(result["invalid_form_role"], "primary")
        self.assertEqual(result["recommendation"]["status"], "MANUAL_REVIEW")
        self.assertIsNone(result["primary"])
        self.assertEqual(result["reader_call_ids"], {"primary": [1, 2], "verifier": []})

    def test_referral_short_circuits_and_second_opinion_can_block(self):
        def reader(_):
            return RECORDS

        first = supported_reading()
        first["criteria"]["tissue_sampling"]["quote"] = "the biopsy is recommended."
        second = supported_reading()
        second["signals"]["target_identity"]["value"] = "different_lesion"
        with patch("harel_review.assess.call", side_effect=[(first, 1), (second, 2)]):
            results = assess(
                self.input, self.root / "output", "compare", None, None, 1, reader=reader
            )
        self.assertEqual(results["single"]["recommendation"]["status"], "APPROVE")
        self.assertEqual(results["dual"]["recommendation"]["status"], "MANUAL_REVIEW")
        self.assertIn("Readers disagree", results["dual"]["recommendation"]["reason"])
        self.assertTrue(results["single"]["quote_restorations"]["first"])
        first["criteria"]["procedure_fit"]["status"] = "insufficient"
        with patch("harel_review.assess.call", return_value=(first, 1)) as model:
            results = assess(
                self.input, self.root / "referral", "compare", None, None, 1, reader=reader
            )
        model.assert_called_once()
        self.assertEqual(results["dual"], results["single"])
        self.assertIsNone(results["dual"]["provenance"]["verifier_model"])
        with patch("harel_review.assess.call", return_value=(second, 2)) as model:
            result = assess(self.input, self.root / "solo", "single", None, None, 1, reader=reader)
        model.assert_called_once()
        self.assertEqual(set(result), {"single"})

    def test_reports_expose_invalid_reference_and_escape_record_text(self):
        def reader(_):
            return {"note.pdf#1": "The biopsy is recommended."}

        primary = supported_reading()
        primary["criteria"]["tissue_sampling"]["refs"] = ["<missing-id>"]
        primary["facts"]["name"] = {"value": "<test-name>", "refs": ["note.pdf#1:1"]}
        with patch("harel_review.assess.call", return_value=(primary, 1)):
            result = assess(self.input, self.root / "output", "dual", None, None, 1, reader=reader)
        self.assertEqual(result["dual"]["recommendation"]["status"], "MANUAL_REVIEW")
        markup = (self.root / "output/dual/report.html").read_text(encoding="utf-8")
        self.assertIn("Unresolved reference", markup)
        self.assertIn("&lt;missing-id&gt;", markup)
        self.assertIn("&lt;test-name&gt;", markup)
        self.assertNotIn("<test-name>", markup)

    def test_one_note_cannot_get_a_dual_approval_through_the_cli(self):
        write_pdf(
            self.input / "note.pdf",
            "Consultation note",
            "Synthetic record",
            ["The biopsy is recommended."],
        )
        passages = load_passages(self.input)
        ref = next(ref for ref, text in passages.items() if "The biopsy is recommended." in text)
        reading = supported_reading(ref, "The biopsy is recommended.")
        for field, fact in reading["facts"].items():
            fact["value"] = [] if field in ("cpt_codes", "diagnoses") else None
            fact["refs"] = []
        reading["facts"]["coagulation_status"]["value"] = "Unknown"
        reading["facts"]["tissue_recommendation"] = {
            "value": "The biopsy is recommended.",
            "refs": [ref],
        }
        for signal in reading["signals"].values():
            signal["refs"] = [ref]
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "offline"}),
            patch(
                "urllib.request.urlopen", side_effect=[response(wire_reading(reading))]
            ) as transport,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.main(
                ["--case", str(self.input), "--output", str(self.root / "out"), "--budget", "1"]
            )
        result = json.loads((self.root / "out/dual/result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["recommendation"]["status"], "MANUAL_REVIEW")
        self.assertEqual(transport.call_count, 1)
        self.assertIsNone(result["provenance"]["verifier_model"])

    def test_reader_accepts_case_insensitive_extensions_and_keeps_page_references(self):
        write_pdf(
            self.input / "two.PDF",
            "Consult",
            "Index 1",
            ["MRN: 29781. Recommendation applies to lesion A."],
        )
        write_pdf(
            self.input / "one.pdf",
            "PFT",
            "Testing",
            ["Pre-bronchodilator FEV1 68% predicted. DLCO 61% predicted. CPT 31629."],
        )
        first = load_passages(self.input)
        (self.input / "two.PDF").rename(self.input / "a.pdf")
        second = load_passages(self.input)
        self.assertEqual({r.replace("two.PDF", "a.pdf"): t for r, t in first.items()}, second)
        self.assertEqual(set(labeled_values(second)["fev1_percent"]), {68})
        self.assertEqual(set(labeled_values(second)["mrn"]), {"29781"})
        ambiguous = labeled_values(
            {"unclear.pdf#1:1": "FEV1 68%; post-BD FEV1 82% predicted. DLCO 1.4 L."}
        )
        self.assertEqual(ambiguous["fev1_percent"], {})
        self.assertEqual(ambiguous["dlco_percent"], {})

    def test_unreadable_or_unsupported_record_causes_review_without_model(self):
        with self.assertRaisesRegex(InputNeedsReview, "No documents"):
            load_passages(self.input)
        writer = PdfWriter()
        writer.add_blank_page(500, 500)
        writer.write(self.input / "scan.pdf")
        with patch("harel_review.assess.call") as model:
            for name, clue in [("blank", "searchable"), ("other", "Unsupported")]:
                with self.subTest(name=name):
                    if name == "other":
                        (self.input / "notes.txt").write_text("Outside supported format")
                    result = assess(self.input, self.root / name, "compare", None, None, 1)
                    self.assertEqual(result["dual"]["recommendation"]["status"], "MANUAL_REVIEW")
                    self.assertIn(clue, result["dual"]["recommendation"]["reason"])
                    self.assertEqual(result["dual"]["provenance"]["type"], "local_intake")
                    self.assertIn(
                        'data-decision="MANUAL_REVIEW"',
                        (self.root / name / "single/report.html").read_text(encoding="utf-8"),
                    )
            model.assert_not_called()

    def test_cli_rejects_invalid_locations_and_caps_before_any_api_call(self):
        base = [
            "--case",
            str(self.input),
            "--output",
            str(self.root / "out"),
            "--budget",
            "2",
        ]
        bad_args = [
            [*base[:-1], "NaN"],
            [*base[:-1], "-1"],
            ["--case", str(self.root / "missing"), *base[2:]],
            [*base[:2], "--output", str(self.input / "out"), *base[-2:]],
            ["--packets", str(self.input), *base[2:]],
        ]
        with (
            contextlib.redirect_stderr(io.StringIO()),
            patch("harel_review.cli.assess") as model,
        ):
            for args in bad_args:
                with self.subTest(args=args), self.assertRaises(SystemExit):
                    cli.main(args)
            model.assert_not_called()
