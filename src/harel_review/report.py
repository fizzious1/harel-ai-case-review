"""Publish the decision, its evidence, and the state of an unfinished review."""

import json
import tempfile
from html import escape
from pathlib import Path

from .reviewer_view import render_review


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=path.parent, delete=False, encoding="utf-8"
        ) as temporary:
            tmp_path = Path(temporary.name)
            temporary.write(text)
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def save(path, data):
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def page(contents, title="Prior authorization review"):
    head = (
        f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)}</title>'
        + """
<style>body{font:16px/1.5 system-ui,sans-serif;color:#213431;max-width:56rem;margin:auto;padding:2rem 1rem}h1,h2{font-family:Georgia,serif}h2{margin-top:2rem}dt{margin-top:.75rem;font-weight:600}dd{margin-left:0}blockquote{margin:.5rem 0 1rem;border-left:2px solid #849b94;padding-left:1rem}a{color:#155e63}summary{cursor:pointer}.findings{border-block:1px solid #d2ded9;margin-block:1.5rem;padding-block:.75rem}.findings>summary{font-weight:600}.note{padding:.7rem 1rem;border-left:3px solid #96712f;background:#faf7ed}li{margin-block:.3rem}code{overflow-wrap:anywhere}</style><main>"""
    )
    return head + "".join(contents) + "</main></html>"


def status_report(dest, run, state, detail):
    save(
        dest / "result.json",
        {"run": run, "processing_status": state, "detail": detail, "recommendation": None},
    )
    headings = {
        "PROCESSING": "Review in progress",
        "FAILED": "Review failed",
        "NOT_REQUESTED": "Workflow not requested",
    }
    write_text(
        dest / "report.html",
        page(
            [
                "<p>Prior authorization review</p>",
                f"<h1>{headings[state]}</h1><p>{escape(detail)}</p>",
                "<p>This run has no current clinical recommendation for this workflow.</p>",
                f"<p>Run <code>{escape(run['id'])}</code></p>",
                '<p><a href="result.json">Run details</a></p>',
            ]
        ),
    )


def write_report(dest, result, folder, *, historical=False):
    """Historical copies retain the quoted passages, since the input files may have changed."""
    json_path = dest / "result.json"
    save(json_path, result)
    write_html_report(dest / "report.html", result, folder, json_path, historical=historical)


def write_html_report(path, result, folder, json_path, *, historical=False):
    """Render a report with links relative to the HTML file the reviewer opens."""
    write_text(path, render_review(path, result, folder, json_path, historical=historical))
