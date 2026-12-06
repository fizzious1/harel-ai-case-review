import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link

from harel_review.run_state import input_digest
from scripts.report_pdf import attach_cited_pages, source_documents


class ReportPdfTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        folder = self.root / "source documents"
        folder.mkdir()
        self.source = folder / "Imaging #2.pdf"
        source = PdfWriter()
        for width in (100, 200):
            source.add_blank_page(width=width, height=300)
        source.write(self.source)

    def test_pdf_citations_open_the_correct_page_after_the_brief_is_moved(self):
        uri = self.source.as_uri()
        brief = PdfWriter()
        brief.add_blank_page(width=300, height=300)
        for number in (2, 1, 2, 9):
            brief.add_annotation(0, Link(rect=(0, 0, 10, 10), url=f"{uri}#page={number}"))
        original = self.root / "brief.pdf"
        brief.write(original)

        export = self.root / "export.pdf"
        attach_cited_pages(original, export, {self.source})
        self.source.unlink()
        moved = self.root / "shared" / "report.pdf"
        moved.parent.mkdir()
        export.rename(moved)

        result = PdfReader(moved)
        self.assertEqual([p.mediabox.width for p in result.pages], [300, 200, 100])
        links = result.pages[0].annotations
        assert links is not None
        annotations = [ref.get_object() for ref in links]
        self.assertTrue(all("/A" not in ann for ann in annotations))
        self.assertEqual(
            [ann["/Dest"][0] for ann in annotations[:3]],
            [result.pages[i].indirect_reference for i in (1, 2, 1)],
        )
        self.assertNotIn("/Dest", annotations[3])

    def test_only_sources_matching_the_recorded_or_live_snapshot_are_attached(self):
        report = self.root / "report.html"
        doc = {
            "filename": self.source.name,
            "url": quote(self.source.relative_to(self.root).as_posix()),
        }
        recorded = {self.source.name: hashlib.sha256(self.source.read_bytes()).hexdigest()}
        live = input_digest(self.source.parent)
        for fingerprint in (recorded, live):
            data = {"documents": [doc], "context": {"input_sha256": fingerprint}}
            self.assertEqual(source_documents(report, data), {self.source})
        self.source.write_bytes(b"replaced source")
        for fingerprint in (recorded, live, None):
            data = {"documents": [doc], "context": {"input_sha256": fingerprint}}
            self.assertEqual(source_documents(report, data), set())
