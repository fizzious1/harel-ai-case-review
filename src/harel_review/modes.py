"""CLI workflows and their published recommendation names."""

WORKFLOW_REPORTS = {
    "single": ("single",),
    "dual": ("dual",),
    "compare": ("single", "dual"),
}

# Older runs stored these names in report directories and trace events.
LEGACY_REPORT_NAMES = {"system1": "single", "hybrid": "dual"}
