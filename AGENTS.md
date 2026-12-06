# Working on the Harel review project

Start with the [README](README.md) for the decision flow, the supplied case and CLI examples. The five PDFs are the evidence. Python owns intake, citation checks, routing and publication. Each model returns a structured reading.

## Changing a reader or its prompt

- Edit the [runtime clinical instructions](src/harel_review/prompts/clinical-review.md) for changes to what both readers are asked. The verifier’s initial input contains the original evidence and questions. A correction identifies the form error or includes that reader’s own evidence draft and the issues Python found. Each role gets one correction in total.
- Use the [reader rules](.claude/rules/rules.md) when a change touches prompts, schemas, provider calls or the review workflow.
- Both readers answer `affects_authorization` with `"yes"` or `"no"` for each discrepancy and cite their explanation. Keep this contract identical across providers.
- Keep model selection separate from the clinical policy. For a new model, verify its API ID, supported output format, request limits and published rates. Add an offline transport test before exposing its alias in the CLI.

## Verifying a change

From the installed project root, run the relevant unittest module while editing. Before handing off a workflow change, run:

```sh
python -m unittest discover -s tests
python -m example.replay
python -m example.replay --referral
```

The supplied case should open as `APPROVE` in `Harel-case.html`. The synthetic anesthesia hold should produce `MANUAL_REVIEW`. Preserve the recorded evidence and identify the provider and model when reporting live results. A live run requires credentials and an explicit USD cap. Exclude local credential files such as `.env`, virtual environments and live ledgers from submission archives.
