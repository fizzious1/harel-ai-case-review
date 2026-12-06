"""Display the offline unittest suite by topic and keep failure diagnostics."""

import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

TOPICS = {
    "api": "API requests and billing",
    "benchmark": "Benchmark generation and scoring",
    "case_replay": "Recorded cases and reports",
    "fact_checks": "Source fact checks",
    "history": "Archived benchmark evidence",
    "intake_v4": "Document intake",
    "measurements": "Clinical measurements",
    "policy": "Authorization decision rules",
    "providers": "Model providers",
    "reader_correction": "Reader corrections",
    "release_workflow": "Report publication and recovery",
    "report_pdf": "PDF source citations",
    "trace_report": "Trace viewer",
    "trace_v4": "Request tracing",
    "workflow": "End-to-end review workflow",
}
TERMS = {
    word.lower(): word
    for word in (
        "API",
        "ASCII",
        "CLI",
        "CPT",
        "DOB",
        "HTML",
        "HTTP",
        "ID",
        "IDs",
        "JSON",
        "PDF",
        "PET",
        "Sol",
        "Luna",
        "Claude",
    )
}


class ReviewerResult(unittest.TextTestResult):
    topic = None

    def __init__(self, stream, descriptions, verbosity, **kwargs):
        super().__init__(stream, descriptions, verbosity, **kwargs)

    def startTest(self, test):
        module = type(test).__module__.rsplit(".", 1)[-1].removeprefix("test_")
        topic = TOPICS.get(module, module.replace("_", " ").title())
        if topic != self.topic:
            if self.topic is not None:
                self.stream.writeln()
            self.stream.writeln(topic)
            self.topic = topic
        # Subtests and teardown errors can change the outcome after the method returns.
        self.outcomes = [
            (label, events, len(events))
            for label, events in (
                ("ERROR", self.errors),
                ("FAIL", self.failures),
                ("UNEXPECTED PASS", self.unexpectedSuccesses),
                ("EXPECTED FAIL", self.expectedFailures),
                ("SKIP", self.skipped),
            )
        ]
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        status = next(
            (label for label, events, before in self.outcomes if len(events) > before), "PASS"
        )
        words = test.id().rsplit(".", 1)[-1].removeprefix("test_").split("_")
        name = " ".join(TERMS.get(word, word) for word in words).replace("lung rads", "Lung-RADS")
        self.stream.writeln(f"  {status:<4}  {name[:1].upper()}{name[1:]}")
        self.stream.flush()


def main():
    suite = unittest.defaultTestLoader.discover("tests", top_level_dir=".")
    if not suite.countTestCases():
        sys.exit("No tests were discovered.")
    runner = unittest.TextTestRunner(
        stream=sys.stderr, resultclass=ReviewerResult, buffer=True, verbosity=0
    )
    # unittest includes buffered logs in the failure traceback and also echoes a copy.
    # Keep the traceback on the runner's stream and discard the duplicate echo.
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
