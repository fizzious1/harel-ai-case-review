import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(
    os.name == "posix" and shutil.which("make"), "Make workflow requires macOS or Linux"
)
class ReviewerSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "src").symlink_to(ROOT / "src")
        self.env = dict(
            os.environ,
            OPENAI_API_KEY="",
            ANTHROPIC_API_KEY="",
            MAKEFLAGS="",
            MFLAGS="",
            PIP_NO_INDEX="1",
        )

    def make(self, target, *settings):
        return subprocess.run(
            [
                "make",
                "-j2",
                "-f",
                str(ROOT / "Makefile"),
                target,
                f"PYTHON={sys.executable}",
                "ENV_FILE=.env",
                *settings,
            ],
            cwd=self.root,
            env=self.env,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    def test_missing_live_credentials_stop_before_install_tests_or_output(self):
        for primary, verifier, needed in (
            ("luna", "sol", "OPENAI_API_KEY"),
            ("haiku-5.5", "sonnet", "ANTHROPIC_API_KEY"),
            ("luna", "claude-sonnet-5-5", "OPENAI_API_KEY and ANTHROPIC_API_KEY"),
        ):
            with self.subTest(primary=primary, verifier=verifier):
                result = self.make("e2e", f"PRIMARY={primary}", f"VERIFIER={verifier}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"Live review requires {needed}.", result.stdout)
                self.assertIn(".env", result.stdout)
                self.assertIn("make run", result.stdout)
                self.assertNotIn("Ran ", result.stdout)
                self.assertFalse((self.root / ".venv").exists())
                self.assertFalse((self.root / "run").exists())

    def test_mixed_providers_can_use_shell_and_custom_key_file(self):
        self.env["OPENAI_API_KEY"] = "offline-openai"
        keys = self.root / "review.env"
        keys.write_text("# ANTHROPIC_API_KEY=disabled\n")
        args = ("PRIMARY=luna", "VERIFIER=sonnet", f"ENV_FILE={keys.name}")
        missing = self.make("check-live-keys", *args)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("Live review requires ANTHROPIC_API_KEY.", missing.stdout)
        self.assertIn(keys.name, missing.stdout)
        keys.write_text("ANTHROPIC_API_KEY='offline-anthropic'\n")
        ready = self.make("check-live-keys", *args)
        self.assertEqual(ready.returncode, 0, ready.stdout)
        self.assertNotIn("offline-openai", ready.stdout)
        self.assertNotIn("offline-anthropic", ready.stdout)
