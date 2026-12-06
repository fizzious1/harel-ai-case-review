"""Run the evidence-first review on searchable PDF packets."""

import argparse
import math
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
from pathlib import Path

from .api import PRICES, api_key
from .assess import assess
from .modes import LEGACY_REPORT_NAMES, WORKFLOW_REPORTS
from .providers import ADV, ALIASES, FAST
from .run_state import publication_lock, review_packet


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument(
        "--case", type=Path, help="Folder containing the source PDFs for one request."
    )
    inputs.add_argument("--packets", type=Path, help="Parent of multiple packet folders.")
    parser.add_argument(
        "--mode",
        choices=WORKFLOW_REPORTS,
        default="dual",
        help="dual verifies approval candidates (default), single uses only the primary reader, "
        "and compare reuses the primary reading to publish both recommendations.",
    )
    for role, default in (("primary", FAST), ("verifier", ADV)):
        parser.add_argument(
            f"--{role}-model",
            default=default,
            type=lambda name: ALIASES.get(name, name),
            choices=sorted(PRICES),
            metavar="MODEL",
            help=f"Model for this role (default: {default}). Use a full model ID or an alias.",
        )
    parser.epilog = "Supported models: " + ", ".join(
        f"{name} ({model})" for name, model in ALIASES.items()
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--budget",
        type=float,
        required=True,
        help="Cumulative estimated USD ceiling for the output ledger.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        help="Optional local file containing OPENAI_API_KEY and/or ANTHROPIC_API_KEY.",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="Number of packets to review concurrently against the same budget ledger.",
    )
    parser.add_argument(
        "--ledger",
        type=Path,
        help="Share a cumulative budget ledger across output directories (default: OUTPUT/usage.sqlite).",
    )
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("Jobs must be positive.")
    if not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("Budget must be finite and positive.")
    source = args.case or args.packets
    if not source.is_dir():
        parser.error(f"Input directory does not exist: {source}")
    if args.output.resolve().is_relative_to(source.resolve()):
        parser.error("Choose an output directory outside the input directory.")
    packets = [source] if args.case else sorted(p for p in source.iterdir() if p.is_dir())
    if not packets:
        parser.error("No packet folders found.")
    ledger = args.ledger or (args.output / "usage.sqlite")
    if ledger.resolve().is_relative_to(source.resolve()):
        parser.error("Choose a budget ledger outside the input directory.")
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    ledger.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for packet in packets:
        dest = args.output if args.case else args.output / packet.name
        for reserved in ("history", "traces", *WORKFLOW_REPORTS["compare"], *LEGACY_REPORT_NAMES):
            if packet.resolve().is_relative_to((dest / reserved).resolve()):
                parser.error(
                    "Choose an output directory that keeps reports separate from input files."
                )

    keys = {
        model: partial(api_key, args.env_file, model)
        for model in (args.primary_model, args.verifier_model)
    }

    def review(packet):
        dest = args.output if args.case else args.output / packet.name

        def run_assessment(staging):
            return assess(
                packet,
                staging,
                args.mode,
                ledger,
                keys,
                args.budget,
                primary_model=args.primary_model,
                verifier_model=args.verifier_model,
            )

        dest.mkdir(mode=0o700, parents=True, exist_ok=True)
        with publication_lock(dest):
            decisions = review_packet(packet, dest, args.mode, run_assessment)
        for name, result in decisions.items():
            print(
                f"{packet.name} · {name} · {result['recommendation']['status']} · {dest / name / 'report.html'}",
                flush=True,
            )

    failures = []
    with ThreadPoolExecutor(max_workers=min(args.jobs, len(packets))) as pool:
        future_packets = {pool.submit(review, packet): packet for packet in packets}
        try:
            for future in as_completed(future_packets):
                packet = future_packets[future]
                try:
                    future.result()
                except Exception as exc:  # noqa: BLE001 - report each failed packet and finish the batch.
                    failure = f"{packet.name}: {exc}"
                    failures.append(failure)
                    print(f"Review failed: {failure}", file=sys.stderr, flush=True)
        except KeyboardInterrupt:
            for future in future_packets:
                future.cancel()
            raise
    if failures:
        parser.exit(1, "Review failed for " + "\n".join(failures) + "\n")
