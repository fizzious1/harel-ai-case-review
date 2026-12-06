"""Build an offline, shareable view of every observable step in a packet batch."""

import argparse
import csv
import json
import os
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from harel_review.modes import LEGACY_REPORT_NAMES

STYLE = """
:root{color-scheme:light dark;--page:#f8faf9;--surface:#fff;--ink:#192b28;--soft:#455c56;--line:#cdd9d4;--accent:#096353}
@media(prefers-color-scheme:dark){:root{--page:#131b19;--surface:#1b2624;--ink:#edf4ef;--soft:#acc3b9;--line:#354e46;--accent:#8de1c7}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1120px;margin:auto;padding:32px clamp(16px,3vw,44px) 60px}a{color:var(--accent);text-underline-offset:.2em}
h1,h2,h3,p,ul{margin:.35em 0 .7em}h1{line-height:1.15}small,.muted{color:var(--soft)}
.meta{padding:.75em 0;border-block:1px solid var(--line)}.controls{display:flex;align-items:center;gap:1em;flex-wrap:wrap;margin:1em 0}
label{font-weight:600}input,select{display:block;font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--line);padding:.35em .6em;border-radius:.25em}
input{width:min(24em,80vw)}.table-wrap{overflow:auto}table{border-collapse:collapse;width:100%;font-size:.92rem}
th,td{padding:.45em .6em;vertical-align:top;text-align:left;border-bottom:1px solid var(--line)}th{font-weight:650}td{overflow-wrap:anywhere}
details{margin:.35em 0;padding:.2em .5em .2em .7em;border-left:2px solid var(--line)}.step{background:var(--surface);border:1px solid var(--line);border-radius:.3em;padding:.45em .75em}
summary{cursor:pointer;overflow-wrap:anywhere}summary small{margin-left:.35em}.step>summary{font-weight:600}
pre{font:13px/1.55 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere;background:var(--page);padding:.6em;margin:.45em 0}
h2{margin-top:1.2em}.issues li{margin:.35em 0}.status{white-space:nowrap}.measures{font-variant-numeric:tabular-nums}
"""
FILTERS = """
<script>
(() => {
 const query=document.querySelector('#packet-query'), filter=document.querySelector('#packet-filter');
 const rows=Array.from(document.querySelectorAll('#packets tbody tr')), count=document.querySelector('#match-count');
 function update(){
   const term=query.value.trim().toLowerCase(); let visible=0;
   for(const row of rows){
     row.hidden=!(row.textContent.toLowerCase().includes(term) && (!filter.value || row.dataset.tags.split(' ').includes(filter.value)));
     if(!row.hidden)visible++;
   }
   count.textContent=visible+' of '+rows.length+' packets';
 }
 query.addEventListener('input',update);filter.addEventListener('change',update);
})();
</script>
"""
EVENT_NAMES = {
    "packet_started": "Review started",
    "input_fingerprint": "Input fingerprint",
    "intake": "Attachment intake",
    "source_index": "Source text and extracted labels",
    "api_request": "Request sent",
    "api_response": "Response received",
    "api_result": "Parsed model assessment",
    "api_cache_hit": "Cached assessment reused",
    "api_error": "API error",
    "api_request_blocked": "Request blocked",
    "reader_check": "Python validated a draft",
    "correction_requested": "Python requested a correction",
    "reader_comparison": "Python compared the two readers",
    "routing": "Python chose the next stage",
    "malformed_retry": "Malformed response retry",
    "decision": "Python recorded a decision",
    "packet_completed": "Review completed",
    "packet_failed": "Review failed",
}
COLUMNS: tuple[str, ...] = (
    "packet",
    "expected",
    "single",
    "dual",
    "sol_ran",
    "repairs",
    "api_requests",
    "estimated_usd",
    "outstanding_usd",
    "attempts",
)


def text(value):
    return escape(str(value), quote=True)


def dump(value):
    return text(
        value if isinstance(value, str) else json.dumps(value, indent=2, ensure_ascii=False)
    )


def section(title, content):
    return f"<details><summary>{text(title)}</summary>{content}</details>"


def data(title, value):
    return section(title, f"<pre>{dump(value)}</pre>")


def doc(title, body):
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{text(title)}</title><style>{STYLE}</style></head><body><main>{body}</main></body></html>"
    )


def table(headings, rows):
    head = "".join(f"<th>{text(c)}</th>" for c in headings)
    body = "".join("<tr>" + "".join(f"<td>{text(c)}</td>" for c in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def issue_list(issues):
    if not issues:
        return "<p>Python recorded zero blockers at this step.</p>"
    items = []
    for issue in issues:
        refs = ", ".join(issue.get("refs", []))
        items.append(f"<li>{text(issue.get('reason', ''))} <small>{text(refs)}</small></li>")
    return '<ul class="issues">' + "".join(items) + "</ul>"


def reader_stage(row):
    label = row.get("reader") or row.get("label", "").rsplit("/", 1)[-1]
    return label.removesuffix("-correction")


def event_body(row):
    kind = row["event"]
    if kind in {"api_request", "api_cache_hit"}:
        payload = row["payload"] if kind == "api_request" else row["lookup_payload"]
        if "messages" in payload:
            instructions, inputs = payload["system"], payload["messages"]
            schema = payload["tools"][0]["input_schema"]
            content_keys = {"system", "messages", "tools"}
        else:
            instructions, inputs = payload["instructions"], payload["input"]
            schema = payload["text"]["format"]
            content_keys = {"instructions", "input", "text"}
        fields = (
            data("Instructions", instructions)
            + data("Model input with source text and any earlier correction", inputs)
            + data("Required response schema", schema)
            + data(
                "Model settings",
                {k: v for k, v in payload.items() if k not in content_keys},
            )
        )
        if kind == "api_cache_hit":
            return fields + data("Reused assessment", row["assessment"])
        return fields + data(
            "Budget reservation and request fingerprint",
            {
                k: v
                for k, v in row.items()
                if k
                in {
                    "call_id",
                    "request_sha256",
                    "budget_usd",
                    "committed_before_usd",
                    "reservation_usd",
                }
            },
        )
    if kind == "api_response":
        return (
            f"<p>{text(row['status'])} · {row['elapsed_seconds']:.1f} seconds · estimated USD {row['measured_usd']:.6f}</p>"
            + data("Exact final message content", row["final_messages"])
            + data("Token usage", row["usage"])
        )
    if kind == "api_result":
        assessment = row["assessment"]
        return "".join(data(k.replace("_", " ").capitalize(), v) for k, v in assessment.items())
    if kind == "intake":
        inventory = row["attachments"]
        inventory_table = table(
            ("Attachment", "Read status", "Pages", "Detail"),
            (
                (
                    entry["filename"],
                    entry["status"],
                    entry.get("page_count") or "—",
                    entry.get("detail", ""),
                )
                for entry in inventory
            ),
        )
        return (
            f"<p>{row['passages']} indexed source passages.</p>"
            + inventory_table
            + data("Full attachment inventory and page issues", inventory)
        )
    if kind == "source_index":
        return (
            data("Source passages by citation ID", row["passages"])
            + data("Independently extracted labeled values", row["labeled_values"])
            + data("Document roles", row["document_roles"])
        )
    if kind == "reader_check":
        checks = row["checks"]

        def check_row(check):
            status = check.get("status") or ("Issues found" if check.get("issues") else "—")
            source = check.get("expected", check.get("selected_quote"))
            observed = check.get("observed", check.get("reader_status", check.get("value")))

            def cell(v):
                if v is None:
                    return "—"
                return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)

            return (
                check.get("field", ""),
                status,
                cell(source),
                cell(observed),
                check.get("reason") or " ".join(i["reason"] for i in check.get("issues", [])),
                ", ".join(check.get("refs", [])),
            )

        return (
            issue_list(row["issues"])
            + section(
                "Field and criterion checks",
                table(
                    (
                        "Field",
                        "Check status",
                        "Source value or quotation",
                        "Reader value",
                        "Reason",
                        "Citation IDs",
                    ),
                    (check_row(c) for c in checks),
                ),
            )
            + data(
                "All checker inputs and results",
                {
                    k: v
                    for k, v in row.items()
                    if k
                    in {
                        "checks",
                        "signals",
                        "lesion_labels",
                        "issues",
                        "reader",
                        "draft",
                        "call_id",
                    }
                },
            )
        )
    if kind == "correction_requested":
        return issue_list(row["issues"]) + data("Structured feedback", row["issues"])
    if kind == "routing":
        decision = (
            "Send the packet to the independent verifier."
            if row["run_sol"]
            else "Finish this workflow after the primary reading."
        )
        return (
            f"<p>{text(decision)} First-stage decision <strong>{text(row['first_decision'])}</strong>.</p>"
            + issue_list(row["reasons"])
        )
    if kind == "reader_comparison":
        return issue_list(row["issues"]) + data("Cross-reader field checks", row["checks"])
    if kind == "decision" and "recommendation" in row:
        rec = row["recommendation"]
        return (
            f"<p><b>{text(rec['status'])}</b></p><p>{text(rec['reason'])}</p>"
            + data("Citations supporting the decision", rec.get("refs", []))
            + data("Reader call IDs", row.get("reader_call_ids", {}))
        )
    return f"<pre>{dump({k: v for k, v in row.items() if k not in {'event', 'seq', 'packet', 'run_id', 'timestamp'}})}</pre>"


def timeline(events):
    parts = []
    for row in events:
        kind = row["event"]
        title = EVENT_NAMES.get(kind, kind.replace("_", " ").capitalize())
        who = {"first": "Primary reader", "blind-review": "Independent verifier"}.get(
            reader_stage(row), ""
        )
        detail = row.get("label", row.get("mode", ""))
        if "draft" in row and isinstance(row["draft"], int):
            detail = f"draft {row['draft']}"
        parts.append(
            f'<details class="step"><summary>{row["seq"]}. {text(title)} {text(who)}'
            f" <small>{text(detail)}</small></summary>{event_body(row)}</details>"
        )
    return "".join(parts)


def read_events(path, packet):
    raw = path.read_bytes()
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if not rows or any(
        r["run_id"] != path.stem or r["packet"] != packet or r["seq"] != n
        for n, r in enumerate(rows, 1)
    ):
        raise ValueError(f"Invalid trace identity or sequence in {path}")
    return rows, raw


def packet_page(source, output, expected):
    state = json.loads((source / "run-status.json").read_text(encoding="utf-8"))
    active = state["id"]
    if state["state"] == "PROCESSING":
        raise ValueError(
            f"{source.name} is still processing. Build the report after the batch finishes."
        )
    traces = sorted((source / "traces").glob("*.jsonl"))
    output.mkdir(mode=0o700, parents=True)
    attempt_data = []
    for path in traces:
        events, raw = read_events(path, source.name)
        attempt_data.append((events[0]["timestamp"], path, events))
        (output / path.name).write_bytes(raw)
        os.chmod(output / path.name, 0o600)
    attempt_data.sort(key=lambda attempt: attempt[0])
    by_id = {path.stem: events for _, path, events in attempt_data}
    latest = by_id.get(active)
    if not latest or latest[-1]["event"] not in {"packet_completed", "packet_failed"}:
        raise ValueError(
            f"Could not find a finished trace for the current attempt in {source.name}."
        )
    all_events = [r for _, _, events in attempt_data for r in events]
    decisions = {
        LEGACY_REPORT_NAMES.get(r["mode"], r["mode"]): r["recommendation"]
        for r in latest
        if r["event"] == "decision" and "recommendation" in r
    }
    routed = next((r for r in latest if r["event"] == "routing"), {})
    published = {
        LEGACY_REPORT_NAMES.get(name, name): decision
        for name, decision in latest[-1].get("modes", {}).items()
    }
    final = decisions.get("dual", decisions.get("single", {}))
    status = state["state"]
    complete = status == "COMPLETED"
    reservations = {}
    for event in all_events:
        if event["event"] == "api_request":
            reservations[(event["run_id"], event["call_id"])] = event["reservation_usd"]
        elif event["event"] == "api_response" or (
            event["event"] == "api_error" and event["measured_usd"] is not None
        ):
            reservations.pop((event["run_id"], event["call_id"]), None)
    counters = {
        "packet": source.name,
        "expected": expected,
        "single": routed.get("first_decision")
        or published.get("single", "—" if complete else "NO_RESULT"),
        "dual": published.get("dual", "—") if complete else status,
        "sol_ran": any(
            r["event"] in {"api_request", "api_cache_hit"} and reader_stage(r) == "blind-review"
            for r in latest
        ),
        "repairs": sum(r["event"] == "correction_requested" for r in all_events),
        "api_requests": sum(r["event"] == "api_request" for r in all_events),
        "estimated_usd": round(
            sum(r["measured_usd"] for r in all_events if r["event"] == "api_response"), 9
        ),
        "outstanding_usd": round(sum(reservations.values()), 9),
        "attempts": len(traces),
    }
    body = [
        f'<p><a href="../../index.html">All packet traces</a></p><h1>{text(source.name)}</h1>',
        (
            f'<p class="meta">Answer key <b>{text(expected)}</b> · Primary reader <b>{text(counters["single"])}</b> · '
            f"Dual <b>{text(counters['dual'])}</b></p>"
        ),
    ]
    if final.get("reason"):
        body.append(f"<p>{text(final['reason'])}</p>")
    for _, path, events in reversed(attempt_data):
        current = path.stem == active
        heading = "Current attempt" if current else "Earlier attempt"
        body.append(
            f"<h2>{heading}</h2><p><small>{text(events[0]['timestamp'])} · {text(path.stem)}</small>"
            f' · <a href="{text(path.name)}" download>Raw JSONL trace</a></p>'
        )
        body.append(timeline(events))
    page = output / "index.html"
    page.write_text(doc(source.name + " · Review trace", "".join(body)), encoding="utf-8")
    return counters


def index_page(rows, has_console=False):
    table_rows = []
    for n, r in enumerate(rows, 1):
        tags = []
        if r["expected"] != "—" and r["dual"] != r["expected"]:
            tags.append("mismatch")
        if r["repairs"]:
            tags.append("repair")
        if not r["sol_ran"]:
            tags.append("skipped")
        tags.append(r["dual"])
        fields = [
            text(r["expected"]),
            text(r["single"]),
            text(r["dual"]),
            "Read" if r["sol_ran"] else "Skipped",
            r["repairs"],
            r["api_requests"],
            f"{r['estimated_usd']:.6f}",
        ]
        table_rows.append(
            f'<tr data-tags="{text(" ".join(tags))}"><td><a href="packets/{n}/index.html">{text(r["packet"])}</a></td>'
            + "".join(f"<td>{v}</td>" for v in fields)
            + "</tr>"
        )
    console_link = (
        ' · <a href="benchmark-console.log" download>Download console log</a>'
        if has_console
        else ""
    )
    total = sum(r["estimated_usd"] for r in rows)
    reserved = sum(r["outstanding_usd"] for r in rows)
    count = sum(r["api_requests"] for r in rows)
    body = (
        f"<h1>Packet review traces</h1><p>Open a packet to follow its attachment intake, model calls, Python checks and decision.</p>"
        f'<p class="meta measures"><b>{len(rows)}</b> packets · <b>{count}</b> API requests · <b>USD {total:.6f}</b> estimated from usage'
        f' · <b>USD {reserved:.6f}</b> unmetered reservations · <a href="packet-summary.csv">Download summary CSV</a>{console_link}</p>'
        '<div class="controls"><label>Find a packet<input id="packet-query" type="search" placeholder="Packet number or decision"></label>'
        '<label>Show<select id="packet-filter"><option value="">All packets</option><option value="mismatch">Differs from answer key</option>'
        '<option value="repair">Correction requested</option><option value="skipped">Verifier skipped</option><option value="MANUAL_REVIEW">Manual review</option>'
        '<option value="FAILED">Failed attempt</option></select></label><span id="match-count" aria-live="polite">'
        f'{len(rows)} of {len(rows)} packets</span></div><div class="table-wrap"><table id="packets"><thead><tr>'
        + "".join(
            f"<th>{c}</th>"
            for c in (
                "Packet",
                "Answer key",
                "Primary reader",
                "Dual",
                "Independent verifier",
                "Corrections",
                "API requests",
                "Est. USD",
            )
        )
        + "</tr></thead><tbody>"
        + "".join(table_rows)
        + "</tbody></table></div>"
        + FILTERS
    )
    return doc("Packet review traces", body)


def build(runs, output, key=None, archive=None, console=None):
    if output.exists() or (archive and archive.exists()):
        raise ValueError("Choose a new trace report directory and ZIP name.")
    if archive and archive.resolve().is_relative_to(output.resolve()):
        raise ValueError("Place the ZIP alongside or outside the viewer directory.")
    scores = runs / "benchmark-results.json"
    expected = {}
    if key:
        expected = {
            name: case["expected"]
            for name, case in json.loads(key.read_text(encoding="utf-8")).items()
        }
    elif scores.is_file():
        expected = {
            row["case"]: row["expected"]
            for row in json.loads(scores.read_text(encoding="utf-8"))["rows"]
        }
    packets = [
        p for p in sorted(runs.iterdir()) if p.is_dir() and (p / "run-status.json").is_file()
    ]
    if not packets:
        raise ValueError("No packet run-status files found in the batch directory.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp) / "report"
        root.mkdir(mode=0o700)
        rows = [
            packet_page(p, root / "packets" / str(n), expected.get(p.name, "—"))
            for n, p in enumerate(packets, 1)
        ]
        if console:
            (root / "benchmark-console.log").write_bytes(console.read_bytes())
        (root / "index.html").write_text(index_page(rows, bool(console)), encoding="utf-8")
        with (root / "packet-summary.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        if archive:
            archive.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=archive.parent) as staged:
                with ZipFile(staged, "w", compression=ZIP_DEFLATED) as bundle:
                    for path in sorted(root.rglob("*")):
                        if path.is_file():
                            bundle.write(path, path.relative_to(root))
                staged.flush()
                os.link(staged.name, archive)
        root.rename(output)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, help="Packet batch output directory")
    parser.add_argument("output", type=Path, help="New self-contained viewer directory")
    parser.add_argument(
        "--key",
        type=Path,
        help="Optional frozen answer key; default is benchmark-results.json in the run directory",
    )
    parser.add_argument(
        "--zip",
        type=Path,
        help="Optional new ZIP containing the complete offline viewer and exact raw traces",
    )
    parser.add_argument(
        "--console", type=Path, help="Optional batch console log to copy unchanged into the viewer"
    )
    args = parser.parse_args()
    rows = build(args.runs, args.output, args.key, args.zip, args.console)
    print(f"{len(rows)} packet timelines · {args.output / 'index.html'}")


if __name__ == "__main__":
    main()
