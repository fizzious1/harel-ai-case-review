"""Generate or verify the 50 frozen contrasts. Requires only pypdf."""

import argparse
import hashlib
import json
import random
from pathlib import Path
from textwrap import wrap

from pypdf import PdfWriter
from pypdf.generic import ContentStream, DictionaryObject, NameObject

DATA = Path(__file__).with_name("data")
CATALOG = DATA / "pairs.tsv"
KEY_HASH = "a30449feb14fe095d5f49802caa42ee904e21b91ad3f867c70fbf7298bb56073"

DOCS = (
    "Request form",
    "Pulmonology note",
    "Chest CT",
    "Laboratory report",
    "Pulmonary function",
)


def write_pdf(path, title, header, paragraphs):
    """Typeset one short digital PDF using the standard PDF Helvetica font."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    commands = ["BT", "/F1 17 Tf", "48 780 Td"]

    def line(value):
        escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.extend([f"({escaped}) Tj", "0 -17 Td"])

    line(title)
    commands.append("/F1 11 Tf")
    for para in ["Synthetic clinical record", header, *paragraphs]:
        for part in wrap(para, width=84):
            line(part)
        line("")
    commands.append("ET")
    stream = ContentStream(None, writer)
    stream.set_data("\n".join(commands).encode("ascii"))
    page.replace_contents(stream)
    with path.open("wb") as f:
        writer.write(f)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate(dest):
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise ValueError("Choose an empty fixture directory.")
    cases = {}
    specs = [s.split("\t") for s in CATALOG.read_text().splitlines() if s]
    rng = random.Random(820602)
    ids = list(range(1, 101))
    rng.shuffle(ids)
    for n, (criterion, family, pos, neg) in enumerate(specs):
        mrn = str(917001 + n)
        header = f"Patient: Rowan Ellis | DOB: 1959-02-18 | MRN: {mrn}"
        target = "right upper lobe posterior segment lesion A"
        statements = {
            "suspicious_nodule": "The current CT shows a spiculated index nodule suspicious for malignancy that requires diagnostic evaluation.",
            "tissue_sampling": "I recommend obtaining tissue from the indexed lesion by biopsy now.",
            "procedure_fit": "The navigable bronchus to the index target and this patient's COPD favor the requested robotic approach over transthoracic sampling.",
            "preliminary_tests": "The current patient panel shows satisfactory coagulation and blood count for the requested biopsy.",
        }
        filenames = [
            [
                "request.pdf",
                "consult.pdf",
                "imaging.pdf",
                "blood.pdf",
                "spirometry.pdf",
            ],
            ["E.pdf", "D.pdf", "C.pdf", "B.pdf", "A.pdf"],
        ][n % 2]
        for sentence, expected in [(pos, "APPROVE"), (neg, "MANUAL_REVIEW")]:
            token = f"packet-{ids.pop():03}"
            folder = dest / "inputs" / token
            folder.mkdir(parents=True)
            content = {**statements, criterion: sentence}
            lines = [
                [
                    f"Requested service: robotic transbronchial lung biopsy of {target}. CPT 31629. Diagnosis R91.1. Date requested: 2026-12-12. Physician: Dr Ellis. Facility: Arbor Hospital."
                ],
                [
                    f"Pulmonology visit concerning {target} in a patient with COPD.",
                    content["tissue_sampling"],
                    content["procedure_fit"],
                ],
                [
                    f"Index site under evaluation: {target}. Area measures 18 by 15 mm.",
                    content["suspicious_nodule"],
                ],
                [content["preliminary_tests"]],
                [
                    "Pre-bronchodilator FEV1 68% predicted. DLCO 61% predicted. The testing physician documents adequate respiratory reserve for the proposed procedure."
                ],
            ]
            for name, title, paragraphs in zip(filenames, DOCS, lines):
                write_pdf(folder / name, title, header, paragraphs)
            changed = {
                "suspicious_nodule": 2,
                "tissue_sampling": 1,
                "procedure_fit": 1,
                "preliminary_tests": 3,
            }[criterion]
            cases[token] = {
                "pair": family,
                "criterion": criterion,
                "expected": expected,
                "document": filenames[changed],
                "decisive": sentence,
                "hashes": {f.name: digest(f) for f in sorted(folder.glob("*.pdf"))},
            }
    if cases != json.loads((DATA / "key.json").read_bytes()):
        raise ValueError("Generated packet evidence differs from the frozen definitions.")
    (dest / "key.json").write_bytes((DATA / "key.json").read_bytes())
    return verify(dest)


def verify(fixtures):
    if digest(fixtures / "key.json") != KEY_HASH:
        raise ValueError("Frozen benchmark key changed.")
    key = json.loads((fixtures / "key.json").read_bytes())
    inputs = fixtures / "inputs"
    if set(key) != {entry.name for entry in inputs.iterdir()}:
        raise ValueError("Unexpected packet directory contents.")
    for token, case in key.items():
        actual = {pdf.name: digest(pdf) for pdf in (inputs / token).iterdir()}
        if actual != case["hashes"]:
            raise ValueError(f"Packet changed: {token}")
    return key


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "fixtures",
        type=Path,
        help="An empty directory for generation, or existing fixtures to verify.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Check saved packet hashes against the frozen answer key.",
    )
    args = parser.parse_args(argv)
    key = verify(args.fixtures) if args.verify else generate(args.fixtures)
    print(f"{len(key)} packets verified. Frozen key SHA-256 {KEY_HASH}")


if __name__ == "__main__":
    main()
