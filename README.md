# Medical prior-authorization review

## What the system reviews

This tool reviews a request for robotic-assisted lung biopsy using the authorization request, clinical notes, chest CT, laboratory results and pulmonary function report. It returns `APPROVE` or `MANUAL_REVIEW` with a reason and source citations in HTML and JSON. A technical failure is reported separately.

## System components

- **Document parser (Python).** Extracts text from searchable PDFs, identifies the five document types and assigns each passage an ID that leads back to its file and page.
- **Primary reader (LLM).** Interprets the records and fills in a structured form. For each clinical criterion it gives a status, an explanation and supporting passages.
- **Evidence validator and routing logic (Python).** Checks the form against the sources, requests corrections for repairable errors and decides whether to refer the case or seek independent verification.
- **Independent verifier (LLM).** Reviews an approval candidate using the same source passages and questions. It submits its own form without seeing the primary reader’s answers.
- **Report generator (HTML and PDF).** In the interactive HTML report, a reviewer can trace a finding to its source, confirm or correct it, and record their own recommendation. The PDF brief summarizes the decision, findings and cited passages for reading or sharing.

## How the recommendation is made

The readers assess four questions:

- Is the nodule suspicious?
- Does a clinician recommend sampling it?
- Does the requested procedure fit the lesion and the patient?
- Do the preliminary tests support proceeding without a clear contraindication?

The validator requires a supported finding for all four criteria, with evidence from the appropriate documents. The reader explains which lesion the clinician recommends sampling. The validator checks that the cited passage exists in a consultation or imaging report and that the reader reported the same known lobe for the request, imaging finding, and recommendation. A discrepancy the reader marks as affecting authorization sends the case to `MANUAL_REVIEW`.

An invalid form or a repairable citation error goes back to that reader once. A clinical reason to refer goes directly to human review. An approval candidate receives an independent reading. The workflow publishes `APPROVE` only after both readings pass validation and their decision-relevant findings agree. [Reader instructions](src/harel_review/prompts/clinical-review.md) · [Decision rules in code](src/harel_review/assess.py) · [Design and limitations](docs/DESIGN.md)

## Inspect the supplied case

Extract the ZIP and open **[Harel-case.html](Harel-case.html)**. Harel’s case `PA-2025-847291` received **`APPROVE`**. The CT describes an 18 × 15 mm suspicious right-upper-lobe nodule. The pulmonologist recommends sampling that lesion and explains why the airway approach fits the patient’s COPD. The EKG was pending, and the records contained no active instruction to defer the biopsy.

Select a citation to read its passage and open the original PDF at that page. The supplied report uses recorded model readings and opens offline. The full JSON includes the patient and request details, findings, both readings and cited evidence. [PDF brief](Harel-case.pdf) · [Full case output](example/output/dual/result.json) · [Five source PDFs](example/input/)

We created a separate fictional request to demonstrate manual review. Open its [manual-review report](example/manual-review/output/dual/report.html) and follow the citation to the clinician’s instruction to defer the biopsy. If a reviewer disagrees with a finding, they can cite the evidence, explain the correction and record their own recommendation. **Confirm** downloads the feedback JSON to the reviewer’s device. In this demo, the team receives feedback only if the reviewer shares that file separately through an approved internal channel. [Feedback and the proposed review queue](docs/DESIGN.md#from-one-report-to-a-shared-review-queue)

## Install and run the application

From the extracted project directory, use Python 3.10+ and GNU Make on macOS or Linux. Each command installs its dependencies as needed. The first PDF run also downloads Chromium. [Browser setup on Linux](https://playwright.dev/python/docs/browsers#install-system-dependencies)

| Command | What it does |
|---|---|
| `make install` | Sets up the project environment. |
| `make run` | Replays the recorded readings against Harel’s five PDFs and opens the interactive HTML report in your browser. Requires no API key. |
| `make e2e` | Runs the offline tests, reviews the same case with live models and opens the new HTML report in your browser. The default cap is USD 3 per invocation, including corrections. |

Either reader can use OpenAI’s GPT-6 Luna or GPT-6.2 Sol, or Anthropic’s Claude Haiku (4.5 or 5.5) or Sonnet (4.6 or 5.5). By default, Luna reads the case and Sol verifies approval candidates. To pair Luna with Sonnet, run `make e2e PRIMARY=luna VERIFIER=sonnet-5.5`. [Model aliases and API IDs](docs/DESIGN.md#running-the-cli-directly)

For live runs, set the key for each selected provider in your environment or a local `.env` file (`OPENAI_API_KEY` for OpenAI, `ANTHROPIC_API_KEY` for Claude). Each provider receives the extracted case text when its reader runs.

The live command prints its output directory. Open `dual/report.html` for the interactive report or `dual/result.json` for the full result. Both Make commands also save a PDF brief. Add `OPEN=0` to skip opening the browser.

## Test the workflow

Run **`make test`** for the offline suite. It checks document intake, citations, approval and referral rules, the one-correction limit and report generation. Each test is listed by name. Failures include their traceback and captured logs.

## Generate the 100 fictional cases

Run **`make packets`** to write 100 cases to `generated/inputs/` and their expected decisions to `generated/key.json`. This runs locally and makes no model calls. Repeating it verifies the same files.

The cases form **50 matched pairs**. In each pair, four PDFs are identical and one decisive passage in the fifth changes. In one pair, the lab reports satisfactory results from the patient’s blood. In its partner, the same numbers belong to lab control material and the patient’s specimen never arrived. The expected decision changes from `APPROVE` to `MANUAL_REVIEW` because the second packet lacks the patient’s lab results. The readers receive the extracted evidence. The scorer uses the separate answer key. [Generation, scoring and saved results](docs/EVALUATION.md)
