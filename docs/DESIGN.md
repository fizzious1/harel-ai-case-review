# Designing a review for a biopsy authorization request

## Problem and decision rule

A request form identifies a procedure. The clinical question is whether imaging, a sampling recommendation, the proposed approach and preliminary test results support that procedure for the same patient and lesion. Together the five documents are a **packet**. Each completed review produces an approval recommendation or a referral to a person. [Four criteria and decision flow](../README.md#how-the-recommendation-is-made) · [Supplied request form](../example/input/01_Prior_Auth_Request_Form.pdf)

## Review workflows

### Single reader (`--mode single`)

The primary reader assesses the packet. The validator checks its answers and citations and publishes one recommendation.

- **Advantage** — An approval can be published as soon as the primary reading passes validation, saving the time and cost of a second model call.
- **Limitation** — A valid citation can still support the wrong interpretation. Harel’s CT describes two nodules, and a single reader can cite the correct page while linking the biopsy recommendation to the wrong nodule.

### Independent verification (`--mode dual`, default)

If the primary review recommends approval after validation, an independent verifier reviews the same evidence. If the primary review recommends manual review, the workflow flags the case for a human reviewer and skips the verifier.

- **Advantage** — The verifier identifies the target lesion from the original evidence without seeing the primary reader’s conclusions. A disagreement can catch an interpretation error even when the citation is valid.
- **Limitation** — A second reading adds time and cost for approval candidates. A mistaken objection can send an eligible case to manual review. Both readers can also miss evidence lost during PDF extraction.

### Audit of the primary reader’s draft (evaluated prototype)

A second reader received the primary reader’s claims and the original passages, then checked whether the evidence supported each claim.

- **Advantage** — The auditor can focus on a specific claim, such as whether the cited consultation recommends sampling the stated nodule. This can reduce the length and cost of the second response.
- **Limitation** — If the draft identifies the wrong nodule, it may steer the auditor toward the same interpretation.

### Independent verification as the default

I chose `dual` as the default because I give more weight to a false approval. It can authorize a procedure the records do not support. An unnecessary referral delays an eligible request and takes reviewer time, but a human can still approve it. I therefore require an independent reading before approval and spend the extra model call only on approval candidates.

In the GPT-5.4 comparison, both verifier designs caught the single reader’s one false approval. Independent verification cost more than auditing the draft, but it sent 11 fewer eligible requests to manual review. I kept `single` as the lower-cost baseline and left draft auditing out of the application.

### Benchmark summary

I [generated 100 synthetic cases](EVALUATION.md#generate-and-inspect-the-packets) with 50 expected approvals and 50 expected referrals. Luna and Sol were evaluated on the single-reader and independent-verification workflows. A separate run with GPT-5.4 mini and GPT-5.4 compared all three review designs on the same cases. Each row shows the total for 100 cases, including the primary reading.

| Workflow | Correct decisions | False approvals | Unnecessary referrals | Input tokens | Output tokens | Est. cost ($) |
|---|---:|---:|---:|---:|---:|---:|
| Single reader (GPT-6 Luna) | 100/100 | 0 | 0 | 415,489 | 165,080 | 0.09786 |
| Independent verification (GPT-6 Luna → GPT-6.2 Sol) | 96/100 | 0 | 4 | 656,380 | 256,210 | 1.24749 |
| Single reader (GPT-5.4 mini) | 97/100 | 1 | 2 | 257,232 | 113,696 | 0.7046 |
| Independent verification (GPT-5.4 mini → GPT-5.4) | 93/100 | 0 | 7 | 383,155 | 263,355 | 3.0788 |
| Audit of the primary draft (GPT-5.4 mini → GPT-5.4) | 82/100 | 0 | 18 | 368,570 | 172,035 | 1.8580 |

Sol referred four cases that Luna had correctly approved. In the separate GPT-5.4 run, rescoring the saved independent readings after a quote-format correction raised the score from 93 to 96 correct decisions with no additional API charge. [Luna–Sol results](EVALUATION.md#measured-decisions-and-costs) · [GPT-5.4 per-case decisions and token counts](../benchmark/results/workflow-comparison.json)

To compare `single` and `dual` with another model pair, use `--mode compare`. It reuses the primary reading and saves both recommendations. [Run a fresh comparison](EVALUATION.md#run-a-fresh-paid-comparison)

## Reader instructions

Both readers receive the same [clinical policy](../src/harel_review/prompts/clinical-review.md). Python adds the packet and its allowed citation IDs at runtime. The Claude client also derives a compact outline of the expected output from the schema. If either reader returns an invalid form, Python sends the field error back once. Form and evidence errors share that reader’s single correction. A second invalid submission goes to manual review. A transport or budget failure leaves the affected workflow without a recommendation. [Provider requests](../src/harel_review/providers.py) · [Schema validation and metering](../src/harel_review/api.py)

## Input format and document parsing

We assume incoming requests follow the format Harel supplied. Each case contains the same five document types as searchable PDFs, with recognizable report headings, labeled request fields and clinical tables. The parser uses headings to identify document types. Filenames and attachment order can vary. An unfamiliar heading or a changed table layout can prevent it from identifying evidence reliably.

Page extraction, document classification and field checks are separate. The `load_packet` function accepts a page reader that returns text keyed by filename and physical page. A new reader can feed the same passage index and citation system. If another institution uses different headings or tables, its format also needs matching classification and field-extraction tests. [PDF intake](../src/harel_review/document_input.py) · [Document classification](../src/harel_review/source_checks.py) · [Measurements](../src/harel_review/measurements.py)

Optical character recognition (OCR) and computer vision were explicitly deferred for the assignment. The supplied files already contain searchable text. If scans or photos become valid inputs, an image reader could recover page text and table structure before indexing. Its acceptance tests should verify numeric values, table columns and source-page citations against the original images.

For example, the lung-function report gives a pre-bronchodilator FEV1 of **62% of predicted**. FEV1 is the volume of air exhaled in the first second. The row, column and units give the number its meaning. The measurement parser checks the table heading and column order before using that value. [Source table, page 1](../example/input/05_Pulmonary_Function_Tests.pdf#page=1) · [Document reader and field checks](../src/harel_review/document_input.py)

### Corrected lung-function measurements

Python keeps each measured value and its source reference. For pre-bronchodilator FEV1 and DLCO (a measure of lung gas transfer), it recognizes explicit replacements in percent predicted in a pulmonary function report. For example, it can read “Pre-BD FEV1 corrected from 68% predicted to 62% predicted.” It also accepts adjacent entries on the same page explicitly labeled current and superseded. Each participating reader must cite the current value and report it correctly. The report preserves the previous value and records the correction. Different dates alone, a competing source for the old value, or an unclear test, unit or replacement leaves the conflict for human review. Other criteria and patient checks still apply. [Correction rules](../src/harel_review/measurements.py) · [Matched regression tests](../tests/test_measurements.py)

## Evidence requirements

Each source ID identifies a filename, physical page and layout block. Python preserves those boundaries even when text contains periods or middle initials. Both readers receive indexed text and labeled values. PDF bytes and page images stay local. Their shared instructions define the clinical questions and the evidence each answer needs. Python builds the response schema with the passage IDs available for that case. For a form error, a correction request identifies the invalid field. For an evidence error, it includes that reader’s draft and the issues Python found. [Shared clinical instructions](../src/harel_review/prompts/clinical-review.md) · [Response schema and checks](../src/harel_review/assess.py)

| Example | Reader interpretation | Deterministic check and consequence |
|---|---|---|
| Patient identity | Separate given, middle and family names and quote the source name exactly. | Verify the cited complete label, compare names across records, accept compatible ordering and optional initials. Two incompatible explicit middle initials refer the packet even if both readers omitted them. |
| Diagnosis and procedure codes | Copy each documented code into its own array item and cite the request. | The form offers the codes extracted from labeled request fields. Without a bounded choice list it enforces the code format. Python checks the submitted codes and citations against the request. |
| Coagulation | Interpret the laboratory report as Normal, Abnormal or Unknown. Record the measurements in the lab summary. | A known status requires a lab citation. When the readers disagree, publish Unknown, retain both assessments and refer the case. The preliminary-tests criterion captures the significance of any abnormal result. |
| CT category | Extract the current target’s Lung-RADS category with a CT citation. | Compare the reported category to the labeled source. A lone transcription mismatch returns to the reader once. A persistent discrepancy refers the case. |
| Discrepancy | Reconcile equivalent statements first. For each unresolved difference, cite the passages, explain the difference and answer “Does it affect authorization?” with `yes` or `no`. | A `yes` from either reader sends the case to manual review. A `no` preserves the note and its citations. An empty list means the reader reported no discrepancies. |
| Clinical recommendation | Interpret the speaker, timing, action, target and language connecting the action to that lesion. | Validate passage IDs and relevant document roles, check the structured action and target, compare the request, image and recommended lesion. The independent reader can disagree on the meaning of a correctly cited passage. |

Each of the four criteria needs a status, explanation and a selected passage. Python restores the quoted text from the indexed source. Laboratory and pulmonary-function references are both required for preliminary testing. A missing role, reader-reported material conflict, or an active hold routes the packet to human review. If a reader’s **only** problems are correctable extraction or citation errors, Python supplies the issues and permits one new draft. A clinical referral from the primary reader goes directly to human review. [Reader checks and routing](../src/harel_review/assess.py) · [Fact checks](../src/harel_review/fact_checks.py) · [Indexing and quotes](../src/harel_review/evidence.py)

## Reviewer feedback

The reviewer needs to answer two questions quickly. Why did this case reach my desk? Does the cited page support that finding? The HTML report puts each reason for referral beside its evidence and links to the original PDF page. The reviewer can confirm the finding or correct it while the document is open. The PDF exported by Make includes the recommendation, cited findings and a copy of each cited page available from the verified source files. Selecting a citation jumps to that page inside the PDF, even when the brief is shared on its own.

For example, suppose a referral says the patient’s lab results are missing, but the reviewer finds them on a page the parser failed to capture. In **Correct this finding**, they can choose **The report missed evidence**, enter the PDF page and exact words, and explain the correction. If the full record supports approval, they can also choose **Recommend approval**. The downloaded JSON ties the original finding and system recommendation to the reviewer’s assessment and evidence. A team member can verify the page and use that example to test a parser fix. A different interpretation of a correctly extracted passage would instead point the investigation toward the reader instructions or evidence checks. [Feedback form](../src/harel_review/reviewer_assets/feedback.html) · [Exported fields](../src/harel_review/reviewer_assets/desk.js)

A processing failure, such as an interrupted API call, produces a status page with the error and no clinical recommendation. The run trace supports that investigation. Finding feedback is available on completed reports. [Report publication](../src/harel_review/report.py)

### From one report to a shared review queue

The demo presents one case report at a time. Feedback stays on the reviewer’s device until they share the exported file. Each export identifies the exact report and finding it concerns, so a correction can be matched to the evidence the reviewer saw.

In production, a companion application could put processed reports in a shared queue. A reviewer would sign in, claim a case, inspect its evidence and submit their assessment directly. Protected shared storage would hold reports and source documents. A database would track assignments, case status and reviewer decisions alongside the original recommendations. The team could then find repeated causes of referral, verify the corrections and turn representative examples into de-identified regression tests.

Shared storage, a multi-user database and the security and patient-privacy controls for that deployment are outside the demo’s scope. A production service would apply the organization’s access, encryption, audit and retention policies to reports and feedback alike, since a correction can contain quotations from a patient’s record.

## Running the CLI directly

For a custom case directory, use the CLI in an activated Python 3.10+ environment. Install once with `python -m pip install .` from the project root. A live run reads the provider key from the environment or the file passed to `--env-file`.

```sh
python -m harel_review --case example/input --output run/custom --budget 3
```

Choose any listed model for either role using its alias or full ID. To mix providers, use `--primary-model luna --verifier-model sonnet` or `--primary-model haiku --verifier-model sol`. In `single` mode, only `--primary-model` is used.

| Alias | API model ID |
|---|---|
| `luna` (default primary) | `gpt-6-luna` |
| `sol` (default verifier) | `gpt-6.2-sol` |
| `haiku-5.5` | `claude-haiku-5-5` |
| `sonnet-5.5` | `claude-sonnet-5-5` |
| `haiku` | `claude-haiku-4-5-20251001` |
| `sonnet` | `claude-sonnet-4-6` |

## Running locally and recovering from failures

Every attempt has a private JSONL trace under the packet’s `traces/` directory. It records file intake, indexed passages, source labels, outgoing API payloads, returned final messages, the parsed assessment, Python checks with citations, corrections, routing, cross-reader comparisons and the decision. The CLI prints packet and stage identifiers immediately. Open the JSONL or use the offline trace viewer. Patient names and medical text can appear in the saved files. OpenAI requests set `store: false`. Claude requests use the Messages API. [Trace code](../src/harel_review/trace.py) · [Viewer instructions](EVALUATION.md#inspect-the-evidence)

The shared SQLite ledger reserves a conservative maximum charge transactionally before each network request. Completed identical requests can reuse the stored assessment. Each correction is metered separately and shares the same cap. For an incomplete response, check the trace and rerun the same command against the same ledger. A recorded output-token truncation permits a larger output allowance on resume. An unmetered transport failure retains its reservation. For separate output directories sharing a budget use the same `--ledger /path/to/usage.sqlite` and budget. In batch mode `--jobs` controls packet concurrency. When both workflows are requested and the verifier fails, the completed first-reader decision remains available if the input has stayed identical. Current mode reports, prior decisions under `history/` and raw attempt traces identify which run produced each result. [API and budget handling](../src/harel_review/api.py) · [Run state](../src/harel_review/run_state.py)

## Limits and next improvement

A required record with a known unreadable page goes directly to manual review, with its filename and physical page number when available. A searchable heading can still conceal a scanned page body, and a table can lose column order during extraction. Human judgment is also needed when a source refers to the correct lesion but gives a weak rationale for the procedure. The next evaluation should use independently reviewed cases in unfamiliar layouts and score the evidence for each decision as well as the final recommendation. [Benchmark method and limitations](EVALUATION.md#how-the-benchmark-works)
