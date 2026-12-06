"""Export the reviewer brief with its cited source pages and optionally open the report."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit
from urllib.request import url2pathname

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, NameObject

from harel_review.run_state import input_digest


def source_documents(report, data):
    """Only attach documents belonging to the report's recorded input snapshot."""
    files = set()
    for doc in data["documents"]:
        if not doc.get("url"):
            continue
        url = urlsplit(urljoin(report.as_uri(), doc["url"]))
        path = Path(url2pathname(url.path))
        if (
            url.scheme == "file"
            and not url.netloc
            and path.name == doc["filename"]
            and path.suffix.lower() == ".pdf"
            and path.is_file()
        ):
            files.add(path)
    fingerprint = data["context"].get("input_sha256")
    try:
        if isinstance(fingerprint, dict):  # Per-document hashes in recorded examples.
            return {
                path
                for path in files
                if hashlib.sha256(path.read_bytes()).hexdigest() == fingerprint.get(path.name)
            }
        folders = {path.parent for path in files}
        if len(folders) == 1 and fingerprint and input_digest(folders.pop()) == fingerprint:
            return files
    except OSError as exc:
        print(f"Could not verify the source files for {report.name}: {exc}", file=sys.stderr)
    return set()


def attach_cited_pages(brief, destination, sources):
    """Convert external file links to internal destinations that travel with the PDF."""
    writer = PdfWriter(clone_from=brief)
    readers = {}
    targets = {}
    for page in list(writer.pages):
        for ref in page.get("/Annots", []):
            annotation = ref.get_object()
            action = annotation.get("/A")
            if not action or action.get("/S") != "/URI":
                continue
            url = urlsplit(action["/URI"])
            if url.scheme != "file":
                continue
            # Missing or changed evidence keeps its printed citation and excerpt.
            del annotation["/A"]
            path = Path(url2pathname(url.path))
            label, _, number = url.fragment.partition("=")
            if url.netloc or path not in sources or label != "page" or not number.isdecimal():
                continue
            page_number = int(number)
            key = path, page_number
            if key not in targets:
                if path not in readers:
                    readers[path] = PdfReader(path)
                original = readers[path]
                if not 1 <= page_number <= len(original.pages):
                    continue
                appended = writer.add_page(
                    original.pages[page_number - 1], excluded_keys=("/Annots", "/AA")
                )
                writer.add_outline_item(
                    title=f"{path.name} · page {page_number}", page_number=appended
                )
                targets[key] = appended.indirect_reference
            annotation[NameObject("/Dest")] = ArrayObject([targets[key], NameObject("/Fit")])
    writer.write(destination)


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path, metavar="REPORT.html")
    opening = parser.add_mutually_exclusive_group()
    opening.add_argument(
        "--open", action="store_true", help="Open the PDFs in the default desktop viewer."
    )
    opening.add_argument(
        "--open-html", action="store_true", help="Open the interactive HTML in the default browser."
    )
    args = parser.parse_args()
    reports = [report.resolve() for report in args.reports]
    for report in reports:
        if report.suffix.lower() != ".html" or not report.is_file():
            parser.error(f"Expected an existing HTML report: {report}")
        if args.open_html:
            print(f"HTML: {report}", flush=True)
            if not webbrowser.open_new_tab(report.as_uri()):
                print(
                    "Could not launch the default browser. Open the HTML path above.",
                    file=sys.stderr,
                )

    pdfs = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.emulate_media(media="print")
        for report in reports:
            page.goto(report.as_uri(), wait_until="load")
            page.locator(".print-brief").wait_for(state="visible")
            page.evaluate("document.fonts.ready")
            pdf = report.with_suffix(".pdf")
            with TemporaryDirectory(dir=pdf.parent) as staging:
                brief = Path(staging) / "brief.pdf"
                draft = Path(staging) / "portable.pdf"
                page.pdf(path=brief, format="A4", print_background=True, prefer_css_page_size=True)
                data = json.loads(page.locator("#review-data").inner_text())
                attach_cited_pages(brief, draft, source_documents(report, data))
                draft.replace(pdf)
            print(f"PDF: {pdf}", flush=True)
            pdfs.append(pdf)
        browser.close()

    if args.open:
        for pdf in pdfs:
            if sys.platform == "win32":
                os.startfile(pdf)
            else:
                viewer = "open" if sys.platform == "darwin" else "xdg-open"
                subprocess.run([viewer, str(pdf)], check=True)


if __name__ == "__main__":
    main()
