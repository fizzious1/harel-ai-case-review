"""Track one local review attempt and preserve earlier published decisions."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from .modes import LEGACY_REPORT_NAMES, WORKFLOW_REPORTS
from .report import save, status_report, write_report
from .trace import event, packet_trace


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def input_digest(packet):
    entries = []
    for path in sorted(packet.iterdir()):
        if path.name.startswith(".") or not path.is_file():
            continue
        content = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                content.update(chunk)
        entries.append((path.name, content.hexdigest()))
    return hashlib.sha256(json.dumps(entries, ensure_ascii=False).encode()).hexdigest()


@contextmanager
def publication_lock(output):
    """SQLite releases the write lock even if the publishing process is killed."""
    with closing(sqlite3.connect(output / "publication.sqlite", timeout=0)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError(f"Could not lock review output {output}: {exc}") from exc
        yield


def archive_decisions(dest):
    """Archive completed outputs, including results created before run tracking."""
    prior_modes = []
    legacy_id = uuid4().hex
    for mode in (*WORKFLOW_REPORTS["compare"], *LEGACY_REPORT_NAMES):
        current = dest / mode / "result.json"
        if not current.is_file():
            continue
        prior_modes.append(mode)
        previous = json.loads(current.read_text(encoding="utf-8"))
        if previous.get("recommendation"):
            previous_id = previous.get("run", {}).get("id", legacy_id)
            try:
                archive_id = UUID(previous_id).hex
            except (TypeError, ValueError, AttributeError):
                archive_id = legacy_id
            archive = dest / "history" / archive_id / mode
            write_report(archive, previous, None, historical=True)
    return prior_modes


def review_packet(packet, dest, mode, run_assessment):
    run_id = uuid4().hex
    relative_trace = Path("traces", f"{run_id}.jsonl")
    with packet_trace(dest / relative_trace, packet.name, run_id):
        event("packet_started", mode=mode, trace_file=relative_trace.as_posix())
        try:
            return _review_packet(packet, dest, mode, run_assessment, run_id, relative_trace)
        except Exception as exc:
            event("packet_failed", error=str(exc) or type(exc).__name__)
            raise


def _review_packet(packet, dest, mode, run_assessment, run_id, relative_trace):
    modes = list(WORKFLOW_REPORTS[mode])
    prior_modes = archive_decisions(dest)
    run = {
        "id": run_id,
        "started_at": timestamp(),
        "finished_at": None,
        "trace_file": relative_trace.as_posix(),
        "input_sha256": None,
        "modes": modes,
        "state": "PROCESSING",
    }

    def mark_omitted():
        for omitted in set(prior_modes).difference(modes):
            status_report(
                dest / omitted,
                run,
                "NOT_REQUESTED",
                "This workflow was omitted from the latest run.",
            )

    def mark(state, detail):
        run["state"] = state
        save(dest / "run-status.json", run)
        for requested in modes:
            status_report(dest / requested, run, state, detail)
        mark_omitted()

    completed_primary = None
    mark("PROCESSING", "The current packet is being evaluated.")
    try:
        run["input_sha256"] = input_digest(packet)
        event("input_fingerprint", input_sha256=run["input_sha256"])
        save(dest / "run-status.json", run)
        # Prepare results away from public paths until all requested outputs are ready.
        with TemporaryDirectory(dir=dest, prefix=".pending-") as staging:
            try:
                results = run_assessment(Path(staging))
            except Exception:
                checkpoint = Path(staging) / "completed-single.json"
                if mode == "compare" and checkpoint.is_file():
                    completed_primary = json.loads(checkpoint.read_text(encoding="utf-8"))
                raise
        if run["input_sha256"] != input_digest(packet):
            raise ValueError("Packet files changed during this review. Run the review again.")
        run.update(finished_at=timestamp(), state="COMPLETED")
        for name in modes:
            result = results[name]
            result["run"] = dict(run)
            write_report(dest / name, result, packet)
        mark_omitted()
        save(dest / "run-status.json", run)
        event(
            "packet_completed",
            modes={name: item["recommendation"]["status"] for name, item in results.items()},
        )
        return results
    except Exception as exc:
        run["finished_at"] = timestamp()
        mark("FAILED", str(exc) or type(exc).__name__)
        if completed_primary is not None and run["input_sha256"] == input_digest(packet):
            completed_primary["run"] = {**run, "state": "COMPLETED"}
            write_report(dest / "single", completed_primary, packet)
            event(
                "decision",
                mode="single",
                recommendation=completed_primary["recommendation"],
                reader_call_ids=completed_primary["reader_call_ids"],
                detail="Completed before verifier failure.",
            )
        raise
