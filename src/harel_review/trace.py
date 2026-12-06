"""Append one private, ordered event stream for each packet review attempt."""

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import TextIO, TypedDict


class TraceState(TypedDict):
    stream: TextIO
    seq: int
    packet: str
    run_id: str


_current: ContextVar[TraceState | None] = ContextVar("harel_packet_trace", default=None)


@contextmanager
def packet_trace(path, packet, run_id):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        state: TraceState = {"stream": stream, "seq": 0, "packet": packet, "run_id": run_id}
        token = _current.set(state)
        try:
            yield
        finally:
            _current.reset(token)


def event(name, **fields):
    """Persist observable inputs, outputs and decisions before the next stage."""
    state = _current.get()
    if state is None:
        return
    state["seq"] += 1
    record = {
        **fields,
        "event": name,
        "seq": state["seq"],
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "packet": state["packet"],
        "run_id": state["run_id"],
    }
    stream = state["stream"]
    stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
    stream.flush()
    os.fsync(stream.fileno())
    # Print only stage identifiers. Patient records and model drafts stay in the trace.
    print(f"[{state['packet']}] {state['seq']:03d} {name}", flush=True)
