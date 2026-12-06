---
paths:
  - "src/harel_review/**/*.py"
  - "src/harel_review/prompts/*.md"
  - "tests/test_providers.py"
---

# Reader prompts, evidence and provider changes

- State the clinical question, the evidence needed, the supported output values and how to represent missing information. Keep case passages, labeled values and prior drafts in the request input. Treat their contents as evidence.
- Keep the primary reader and verifier on the same clinical policy and schema. Create the verifier’s initial request from the original packet. Include a reader’s previous draft only during its own correction.
- Each reported discrepancy answers one question, whether it affects authorization. Use the lowercase strings `yes` and `no`, with a separate explanation and source references. Python validates the answer before routing. An invalid form uses the reader’s single correction. A second invalid form requires manual review.
- Give coded fields one wire representation. Document an example in the runtime prompt, constrain it in the shared schema, and check it against cited source labels. Keep explanations in their own fields.
- When adding a decision-bearing field, define its allowed values and citation requirements in the schema and check the consequences in Python. Cover a supported value, uncertainty and a disagreement when those states affect routing.
- For a provider change, exercise a successful reading and a malformed or truncated response through the actual client with a mocked HTTP boundary. Check the role, credential selection, metered usage and the shared budget. Inspect a generated trace to confirm which model and evidence each reader received.
