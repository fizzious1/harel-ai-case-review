import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from pypdf import PdfReader, PdfWriter

from benchmark.generate import write_pdf
from harel_review.assess import assess
from harel_review.document_input import InputNeedsReview, load_packet
from harel_review.evidence import index_passages
from tests.helpers import RECORDS, supported_reading


class AttachmentIntakeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def write_note(self):
        path = self.folder / "note.pdf"
        write_pdf(
            path,
            "Pulmonology note",
            "Patient: Margaret A. Johnson",
            ["Felix D. Cole, MD, recommends tissue sampling of the RUL target."],
        )
        return path

    def test_extra_unreadable_and_unsupported_files_preserve_all_readable_evidence(self):
        self.write_note()
        expected, _ = load_packet(self.folder)
        PdfWriter().write(self.folder / "zero.pdf")
        (self.folder / "broken.pdf").write_bytes(b"arbitrary non-PDF content")
        (self.folder / "unrelated.txt").write_text("Irrelevant attachment")
        actual, inventory = load_packet(self.folder)
        self.assertEqual(actual, expected)
        entries = {item["filename"]: item for item in inventory}
        self.assertEqual(
            {name: item["status"] for name, item in entries.items()},
            {
                "note.pdf": "readable",
                "zero.pdf": "unreadable",
                "broken.pdf": "unreadable",
                "unrelated.txt": "unsupported",
            },
        )
        self.assertEqual(entries["zero.pdf"]["page_count"], 0)
        self.assertTrue(all(item["detail"] for item in entries.values()))

    def test_partial_document_retains_original_page_numbers_and_reports_missing_page(self):
        path = self.write_note()
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.add_page(PdfReader(path).pages[0])
        writer.write(self.folder / "both.pdf")
        path.unlink()
        passages, (entry,) = load_packet(self.folder)
        self.assertTrue(passages)
        self.assertTrue(all(ref.startswith("both.pdf#2:") for ref in passages))
        self.assertEqual(entry["status"], "partial")
        self.assertEqual(entry["page_count"], 2)
        self.assertEqual(entry["readable_pages"], [2])
        self.assertEqual([error["page"] for error in entry["page_issues"]], [1])

    def test_all_unusable_retains_complete_intake_inventory(self):
        PdfWriter().write(self.folder / "zero.pdf")
        (self.folder / "unrelated.txt").write_text("Irrelevant attachment")
        with self.assertRaises(InputNeedsReview) as error:
            load_packet(self.folder)
        self.assertEqual(
            {x["filename"] for x in error.exception.inventory}, {"zero.pdf", "unrelated.txt"}
        )
        self.assertIn("zero pages", str(error.exception))
        self.assertIn("Unsupported", str(error.exception))

    def test_unreadable_page_in_each_required_role_refers_before_either_reader(self):
        call = Mock(side_effect=AssertionError("Incomplete required records must refer at intake"))
        for document in "abcde":
            with self.subTest(document=document):
                pages = {**RECORDS, f"{document}.pdf#2": ""}
                results = assess(
                    self.folder,
                    self.folder / "out",
                    "compare",
                    None,
                    None,
                    0,
                    reader=Mock(return_value=pages),
                    model_call=call,
                )
                for result in results.values():
                    self.assertEqual(result["recommendation"]["status"], "MANUAL_REVIEW")
                    self.assertIn(f"{document}.pdf, page 2", result["recommendation"]["reason"])
                    self.assertEqual(result["call_ids"], [])
        call.assert_not_called()

    def test_fully_scanned_required_role_and_unreadable_extra(self):
        pages = {**RECORDS, "d.pdf#1": ""}
        call = Mock(side_effect=AssertionError("Missing laboratory evidence"))
        result = assess(
            self.folder,
            self.folder / "out",
            "dual",
            None,
            None,
            0,
            reader=lambda _: pages,
            model_call=call,
        )["dual"]
        self.assertIn("d.pdf, page 1", result["recommendation"]["reason"])
        self.assertIn("lab", result["recommendation"]["reason"])
        call.assert_not_called()

        pages = {**RECORDS, "extra.pdf#1": ""}
        call = Mock(side_effect=[(supported_reading(), 1), (supported_reading(), 2)])
        result = assess(
            self.folder,
            self.folder / "complete",
            "dual",
            None,
            None,
            0,
            reader=lambda _: pages,
            model_call=call,
        )["dual"]
        self.assertEqual(result["recommendation"]["status"], "APPROVE")
        self.assertEqual(result["attachments"][-1]["status"], "unreadable")

    def test_layout_blocks_keep_punctuation_and_wrapped_field_values(self):
        self.write_note()
        passages, _ = load_packet(self.folder)
        self.assertIn("Patient: Margaret A. Johnson", passages.values())
        self.assertIn(
            "Felix D. Cole, MD, recommends tissue sampling of the RUL target.", passages.values()
        )
        self.assertEqual(
            index_passages({"a.pdf#2": "Patient: Margaret A.\nJohnson\n\nSUVmax: 4.2"}),
            {"a.pdf#2:1": "Patient: Margaret A. Johnson", "a.pdf#2:2": "SUVmax: 4.2"},
        )


if __name__ == "__main__":
    unittest.main()
