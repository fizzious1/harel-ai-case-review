# Evaluating the review workflow with fictional cases

The offline test suite checks the application’s behavior. A separate evaluation sends fictional cases to the readers and compares their recommendations with expected decisions. It asks whether a change in the evidence changes the decision for the right reason.

## How the benchmark works

The generator builds 50 matched pairs from a catalog of written scenarios. Each pair starts with a fictional request for robotic lung biopsy and five searchable PDFs. Patient identifiers, requested procedure, document layout and four PDFs stay the same within the pair. In the fifth PDF, one passage changes the evidence for one of Harel’s four criteria. Each packet receives a neutral identifier. [Passage pairs](../benchmark/data/pairs.tsv) · [Generator](../benchmark/generate.py)

| Pair member | Decisive laboratory evidence | Expected decision |
|---|---|---|
| Packet 085 | The lab tested the patient’s blood and found satisfactory results. | `APPROVE` |
| Packet 018 | The figures came from control material. The patient’s specimen never arrived. | `MANUAL_REVIEW` |

The patient still needs the biopsy in the second packet. The missing patient results prevent the preliminary-tests criterion from passing. Other pairs change which lesion was imaged, whether a clinician recommended sampling, or whether the proposed route reaches the target. [Expected decisions and decisive passages](../benchmark/data/key.json)

## Generate and inspect the packets

From the project root, run `make packets`. The command creates 100 folders under `generated/inputs/`, each containing five PDFs. The separate `generated/key.json` records the expected decision, changed document, decisive passage and file hashes. An existing dataset is checked against those hashes. To build a second copy elsewhere, use `make packets PACKETS_DIR=generated-copy`.

Generation is deterministic. A fresh directory gives the same 50 pairs. To design a genuinely new pair, choose one criterion, write two versions of its decisive passage and assign the expected decisions before running either model. Keep the remaining evidence identical and give each case a neutral ID. Extending the bundled set also requires updating the scenario catalog, the generator’s fixed set of IDs, the reference answer key and its integrity tests. [Scenario catalog](../benchmark/data/pairs.tsv) · [Generator checks](../tests/test_benchmark.py)

## Measured decisions and costs

The design study compared three workflows using GPT-5.4 mini and GPT-5.4. The separate run below used GPT-6 Luna and GPT-6.2 Sol on the same 100 cases. Luna read every case. Sol independently reviewed the 50 approval candidates. Only the scorer received the answer key. [Workflow comparison](DESIGN.md#benchmark-summary) · [Luna–Sol run evidence](../benchmark/results/evidence.zip)

| Workflow | Correct decisions | False approvals | Unnecessary referrals | Input tokens | Output tokens | Est. cost ($) |
|---|---:|---:|---:|---:|---:|---:|
| Single reader (Luna) | 100/100 | 0 | 0 | 415,489 | 165,080 | 0.09786 |
| Independent verification (Luna + Sol) | 96/100 | 0 | 4 | 656,380 | 256,210 | 1.24749 |

In all four additional referrals, the verifier accepted the identity of the target but judged the rationale for the robotic route insufficient. These labels were written by the scenario authors. Measuring performance on unfamiliar requests would require independently reviewed cases and different document layouts. [All 100 decisions](../benchmark/results/packet-outcomes.csv) · [Case summaries and costs](../benchmark/results/worked-cases.json)

## Inspect the evidence

Open the offline trace viewer and choose packet 065. Expand the primary reading, its citation correction and the independent verifier’s assessment to see how the final recommendation was reached. The timeline includes the outgoing instructions, cited passages, returned form and validation results. [Trace viewer](../benchmark/results/traces/index.html)

## Run a fresh paid comparison

Run `make packets` first. From the project root on macOS or Linux, the commands below use the installed environment. Set `OPENAI_API_KEY` for the default readers or supply the provider keys in a local `.env` file. The USD 5 ceiling covers both workflows and all six workers. Only the first command calls models. The other commands score the saved decisions and build an offline viewer.

```sh
.venv/bin/python -m harel_review --packets generated/inputs --mode compare --output benchmark-run --jobs 6 --budget 5 --env-file .env
.venv/bin/python -m benchmark.score generated benchmark-run
.venv/bin/python -m benchmark.trace_report benchmark-run trace-viewer --key generated/key.json --zip trace-viewer.zip
```

Open `trace-viewer/index.html`. Use a fresh output directory for an independent run. To resume after an interruption, reuse the same directory and budget. The scorer checks the input hashes, verifies that the two workflows shared the first reading and records any missing decision. [Scorer](../benchmark/score.py) · [Budget and recovery](DESIGN.md#running-locally-and-recovering-from-failures)
