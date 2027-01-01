#!/usr/bin/env python3
"""End-to-end tests for drill.py in local mode (no GATEWAY).

Each test builds a throwaway directory holding copies of drill.py, verify.py
and make_demo.py, generates the demo dumps there, and runs the drill.

Python stdlib only.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
COPY = ("drill.py", "verify.py", "make_demo.py")
TIMEOUT = 120


class DrillCase(unittest.TestCase):
    """Base: temp dir with the drill, the verifier and the demo dumps."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        for name in COPY:
            shutil.copy(os.path.join(HERE, name), os.path.join(self.dir, name))
        subprocess.run(
            [sys.executable, "make_demo.py"],
            cwd=self.dir,
            check=True,
            capture_output=True,
            timeout=TIMEOUT,
        )

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, name):
        return os.path.join(self.dir, name)

    def drill(self, dump):
        """Run drill.py on a dump; return its certificate dict."""
        env = os.environ.copy()
        env.pop("GATEWAY", None)
        env.pop("CHECKPOINT", None)
        cert_path = self.path("certificate.json")
        if os.path.exists(cert_path):
            os.remove(cert_path)
        proc = subprocess.run(
            [sys.executable, "drill.py", dump],
            cwd=self.dir,
            capture_output=True,
            env=env,
            timeout=TIMEOUT,
        )
        self.assertEqual(
            proc.returncode,
            0,
            "drill.py exited %d: %s"
            % (proc.returncode, proc.stderr.decode("utf-8", "replace")),
        )
        self.assertTrue(os.path.exists(cert_path), "no certificate.json written")
        with open(cert_path, encoding="utf-8") as handle:
            cert = json.load(handle)
        cert["_stderr"] = proc.stderr.decode("utf-8", "replace")
        return cert

    def seed_history(self):
        """A good run must come first: it writes history.json."""
        cert = self.drill("good.sql")
        self.assertEqual(cert["verdict"], "PASS", cert.get("problems"))
        return cert

    def use_stub_verify(self, source):
        with open(self.path("verify.py"), "w", encoding="utf-8") as handle:
            handle.write(source)


class TestDumps(DrillCase):
    def test_good_dump_passes(self):
        cert = self.seed_history()
        self.assertEqual(cert["tables"], {"orders": 500})
        self.assertEqual(cert["problems"], [])
        with open(self.path("history.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"orders": 500})

    def test_shrunk_dump_fails(self):
        self.seed_history()
        cert = self.drill("shrunk.sql")
        self.assertEqual(cert["verdict"], "FAIL")
        self.assertTrue(
            any("orders" in problem for problem in cert["problems"]),
            cert["problems"],
        )

    def test_truncated_dump_fails(self):
        self.seed_history()
        cert = self.drill("truncated.sql")
        self.assertEqual(cert["verdict"], "FAIL")
        self.assertEqual(cert["tables"], {})
        self.assertIn("restore failed", cert["problems"])


class TestUntrustedOutput(DrillCase):
    def test_duplicate_result_lines_rejected(self):
        """Two result lines from the dirty side must be rejected, not merged."""
        self.use_stub_verify(
            'import json\n'
            'line = "DRILL_RESULT " + json.dumps({"ok": True, "tables": {"orders": 500}})\n'
            'print(line)\n'
            'print(line)\n'
        )
        cert = self.drill("good.sql")
        self.assertEqual(cert["verdict"], "FAIL")
        self.assertEqual(cert["tables"], {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
