"""Tests for cc-parallel.sh, run against a stub `claude` that records each call.

Run from the repo root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

The stub never calls the real CLI. Target repos are empty temp directories.
"""
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parent / "cc-parallel.sh"

STUB = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys, time
    log = os.environ["STUB_LOG"]
    name = os.path.basename(os.getcwd())
    start = time.time()
    time.sleep(float(os.environ.get("STUB_SLEEP", "0")))
    with open(os.path.join(log, name + ".call"), "w") as f:
        json.dump({"argv": sys.argv[1:], "start": start, "end": time.time()}, f)
    print(json.dumps({"total_cost_usd": 0.01, "result": "done"}))
    sys.exit(1 if name in os.environ.get("STUB_FAIL", "").split(",") else 0)
    """)


class CcParallelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.bin, self.log, self.out = root / "bin", root / "log", root / "out"
        for d in (self.bin, self.log):
            d.mkdir()
        stub = self.bin / "claude"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def repos(self, n):
        paths = []
        for i in range(n):
            p = self.root / f"repo{i}"
            p.mkdir()
            paths.append(str(p))
        return paths

    def run_script(self, *args, sleep="0", fail=""):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", STUB_LOG=str(self.log),
                   STUB_SLEEP=sleep, STUB_FAIL=fail)
        return subprocess.run(["bash", str(SCRIPT), "--output-dir", str(self.out), *args],
                              capture_output=True, text=True, env=env, timeout=60)

    def calls(self):
        return {p.stem: json.loads(p.read_text()) for p in self.log.glob("*.call")}

    def argv(self, name):
        return self.calls()[name]["argv"]

    @staticmethod
    def value(argv, flag):
        return argv[argv.index(flag) + 1]

    def test_ad_hoc_defaults_cap_turns_and_budget(self):
        r = self.run_script("do it", *self.repos(1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        argv = self.argv("repo0")
        self.assertEqual(self.value(argv, "--max-turns"), "10")
        self.assertEqual(self.value(argv, "--max-budget-usd"), "5")
        self.assertEqual(self.value(argv, "--permission-prompts"), "none")
        self.assertNotIn("--permission-mode", argv)

    def test_preset_defaults_apply_only_when_not_given(self):
        repo = self.repos(1)[0]
        self.run_script("--preset", "security-pr", repo)
        argv = self.argv("repo0")
        self.assertEqual(self.value(argv, "--max-turns"), "15")
        self.assertEqual(self.value(argv, "--max-budget-usd"), "5")
        self.run_script("--preset", "security-pr", "--max-turns", "3", "--max-budget-usd", "0.5", repo)
        argv = self.argv("repo0")
        self.assertEqual(self.value(argv, "--max-turns"), "3")
        self.assertEqual(self.value(argv, "--max-budget-usd"), "0.5")
        self.assertEqual(self.value(argv, "--permission-mode"), "dontAsk")

    def max_overlap(self):
        events = []
        for c in self.calls().values():
            events += [(c["start"], 1), (c["end"], -1)]
        running = peak = 0
        for _, step in sorted(events, key=lambda e: (e[0], e[1])):
            running += step
            peak = max(peak, running)
        return peak

    def test_jobs_caps_concurrency(self):
        r = self.run_script("--jobs", "2", "do it", *self.repos(5), sleep="0.5")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.calls()), 5)
        self.assertEqual(self.max_overlap(), 2)

    def test_jobs_one_runs_serially(self):
        self.run_script("--jobs", "1", "do it", *self.repos(3), sleep="0.2")
        self.assertEqual(len(self.calls()), 3)
        self.assertEqual(self.max_overlap(), 1)

    def test_failures_are_counted_and_every_repo_reported(self):
        r = self.run_script("--jobs", "1", "do it", *self.repos(3), fail="repo0,repo2")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(len(self.calls()), 3)
        for name, status in (("repo0", "FAILED"), ("repo1", "OK"), ("repo2", "FAILED")):
            self.assertRegex(r.stdout, rf"{name}\s+{status}")
        self.assertRegex(r.stdout, r"Total cost:\s+\$0\.03\b")

    def test_ad_hoc_permission_passthrough(self):
        self.run_script("--permission-mode", "acceptEdits", "--allowed-tools", "Read,Bash(make test *)",
                        "do it", *self.repos(1))
        argv = self.argv("repo0")
        self.assertEqual(self.value(argv, "--permission-mode"), "acceptEdits")
        self.assertEqual(self.value(argv, "--allowedTools"), "Read,Bash(make test *)")

    def test_refused_permission_options_start_nothing(self):
        repo = self.repos(1)[0]
        cases = [
            ("--permission-mode", "bypassPermissions", "do it", repo),
            ("--permission-mode", "yolo", "do it", repo),
            ("--preset", "security-pr", "--permission-mode", "acceptEdits", repo),
            ("--preset", "security-pr", "--allowed-tools", "Bash", repo),
            # ways around the refusal
            ("--permission-mode=bypassPermissions", "do it", repo),
            ("--dangerously-skip-permissions", "do it", repo),
            ("--permission-mode", "BypassPermissions", "do it", repo),
            ("--permission-mode", "plan", "--permission-mode", "bypassPermissions", "do it", repo),
            ("--permission-mode", "acceptEdits", "--preset", "security-pr", repo),
            ("--allowed-tools", "Bash", "--preset", "security-pr", repo),
            ("--allowed-tools", "--dangerously-skip-permissions", "do it", repo),
            ("--permission-mode", "--dangerously-skip-permissions", "do it", repo),
        ]
        for args in cases:
            with self.subTest(args=args):
                r = self.run_script(*args)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(self.calls(), {})

    def test_invalid_numbers_start_nothing(self):
        repo = self.repos(1)[0]
        for args in (("--jobs", "0"), ("--jobs", "x"), ("--max-budget-usd", "0"),
                     ("--max-budget-usd", "0.00"), ("--max-budget-usd", "-1"), ("--max-turns", "0"),
                     ("--jobs", "10000"), ("--jobs", "9223372036854775808")):
            with self.subTest(args=args):
                r = self.run_script(*args, "do it", repo)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(self.calls(), {})

    def test_option_without_value_is_an_error(self):
        repo = self.repos(1)[0]
        for opt in ("--max-turns", "--max-budget-usd", "--jobs", "--permission-mode", "--allowed-tools"):
            with self.subTest(opt=opt):
                r = self.run_script("do it", repo, opt)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("needs a value", r.stderr)
                self.assertEqual(self.calls(), {})


if __name__ == "__main__":
    unittest.main()
