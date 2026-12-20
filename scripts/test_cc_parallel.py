"""Tests for cc-parallel.sh, run against a stub `claude` that records each call.

Run from the repo root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

The stub never calls the real CLI. Target repos are empty temp directories.
"""
import json
import os
import re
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
        json.dump({"argv": sys.argv[1:], "start": start, "end": time.time(),
                   "scrub": os.environ.get("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB")}, f)
    if os.environ.get("STUB_RAW"):
        print(os.environ["STUB_RAW"])
    else:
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

    def run_script(self, *args, sleep="0", fail="", raw="", key="test-key", home=None, outdir=True, path=None):
        # HOME points at an empty temp dir so the operator's own settings never leak in.
        env = dict(os.environ, PATH=path or f"{self.bin}:{os.environ['PATH']}", STUB_LOG=str(self.log),
                   STUB_SLEEP=sleep, STUB_FAIL=fail, STUB_RAW=raw,
                   HOME=str(home or self.root / "home"))
        env.pop("CLAUDE_CONFIG_DIR", None)
        env.pop("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", None)
        env.pop("ANTHROPIC_API_KEY", None)
        if key:
            env["ANTHROPIC_API_KEY"] = key
        out = ["--output-dir", str(self.out)] if outdir else []
        return subprocess.run(["bash", str(SCRIPT), *out, *args],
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

    def test_help_exits_zero_and_prints_usage(self):
        for flag in ("--help", "-h"):
            with self.subTest(flag=flag):
                r = self.run_script(flag, outdir=False)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("Usage:", r.stdout)
        r = self.run_script("--no-such-option", outdir=False)
        self.assertNotEqual(r.returncode, 0)

    def test_output_dir_and_preset_without_value_say_needs_a_value(self):
        repo = self.repos(1)[0]
        for opt in ("--output-dir", "--preset"):
            with self.subTest(opt=opt):
                r = self.run_script("do it", repo, opt, outdir=False)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("needs a value", r.stderr)
                self.assertNotIn("unbound", r.stderr)
                self.assertEqual(self.calls(), {})

    def test_same_folder_name_gets_its_own_result_slot(self):
        a, b = self.root / "a" / "proj", self.root / "b" / "proj"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        r = self.run_script("--jobs", "1", "do it", str(a), str(b), fail="proj")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(len(list(self.out.glob("*.json"))), 2)
        self.assertEqual(len(list(self.out.glob("*.log"))), 2)
        self.assertEqual(len(re.findall(r"proj\S*\s+FAILED", r.stdout)), 2, r.stdout)

    def test_every_target_missing_does_not_crash(self):
        r = self.run_script("do it", str(self.root / "nope1"), str(self.root / "nope2"))
        self.assertNotIn("unbound", r.stderr)
        self.assertEqual(self.calls(), {})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_exit_code_never_wraps_to_zero(self):
        n = 256
        parent = self.root / "many"
        parent.mkdir()
        for i in range(n):
            (parent / f"r{i}").mkdir()
        names = ",".join(f"r{i}" for i in range(n))
        r = self.run_script("--jobs", "40", "do it", *[str(parent / f"r{i}") for i in range(n)], fail=names)
        self.assertEqual(r.returncode, 255, r.stderr[-300:])

    def test_unreadable_cost_is_counted_and_total_is_a_lower_bound(self):
        raw = '{"total_cost_usd": 0.5, "result": "x"}\ntrailing text'
        r = self.run_script("do it", *self.repos(2), raw=raw)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = r.stdout + r.stderr
        self.assertRegex(out, r"(?i)lower bound")
        self.assertRegex(out, r"2 run")

    def test_readable_costs_show_no_warning(self):
        r = self.run_script("do it", *self.repos(2))
        self.assertNotRegex(r.stdout + r.stderr, r"(?i)lower bound")

    def test_security_presets_pass_bare(self):
        repo = self.repos(1)[0]
        for preset in ("security-pr", "security-all"):
            with self.subTest(preset=preset):
                r = self.run_script("--preset", preset, repo)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("--bare", self.argv("repo0"))

    def test_validate_preset_and_ad_hoc_stay_without_bare(self):
        repo = self.root / "repo0"
        repo.mkdir()
        (repo / "Makefile").write_text("validate:\n\ttrue\n")
        r = self.run_script("--preset", "validate", str(repo))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("--bare", self.argv("repo0"))
        self.assertIsNone(self.calls()["repo0"]["scrub"])
        r = self.run_script("do it", str(repo))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("--bare", self.argv("repo0"))
        self.assertIsNone(self.calls()["repo0"]["scrub"])

    def test_bare_runs_scrub_credentials_from_tool_subprocesses(self):
        repo = self.repos(1)[0]
        for args in (("--preset", "security-pr", repo), ("--preset", "security-all", repo),
                     ("--bare", "do it", repo)):
            with self.subTest(args=args):
                r = self.run_script(*args)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.calls()["repo0"]["scrub"], "1")

    def test_whitespace_only_api_key_counts_as_unset(self):
        repo = self.repos(1)[0]
        r = self.run_script("--preset", "security-pr", repo, key="  \t ")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ANTHROPIC_API_KEY", r.stderr)
        self.assertEqual(self.calls(), {})

    def test_bare_without_api_key_fails_early(self):
        repo = self.repos(1)[0]
        for args in (("--preset", "security-pr", repo), ("--bare", "do it", repo)):
            with self.subTest(args=args):
                r = self.run_script(*args, key="")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("needs ANTHROPIC_API_KEY set", r.stderr)
                self.assertNotIn("unbound variable", r.stderr)
                self.assertEqual(self.calls(), {})

    def write_user_settings(self, mode):
        home = self.root / "home"
        (home / ".claude").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"defaultMode": mode}}))

    def test_user_level_bypass_default_refuses_ad_hoc_run(self):
        self.write_user_settings("bypassPermissions")
        r = self.run_script("do it", *self.repos(1))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("defaultMode", r.stderr)
        self.assertEqual(self.calls(), {})

    def test_user_level_bypass_default_is_overridden_by_explicit_mode_and_presets(self):
        self.write_user_settings("bypassPermissions")
        repo = self.repos(1)[0]
        r = self.run_script("--permission-mode", "dontAsk", "do it", repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.run_script("--preset", "security-pr", repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("defaultMode", r.stderr)
        self.assertEqual(self.value(self.argv("repo0"), "--permission-mode"), "dontAsk")

    def path_without_jq(self):
        farm = self.root / "nojq"
        farm.mkdir()
        for d in ("/usr/bin", "/bin"):
            for f in Path(d).iterdir():
                if f.name != "jq" and not (farm / f.name).exists():
                    (farm / f.name).symlink_to(f)
        return f"{self.bin}:{farm}"

    def test_guard_without_jq_stops_with_a_warning(self):
        self.write_user_settings("acceptEdits")
        r = self.run_script("do it", *self.repos(1), path=self.path_without_jq())
        self.assertNotEqual(r.returncode, 0)
        self.assertRegex(r.stderr, r"jq")
        self.assertEqual(self.calls(), {})

    def test_guard_with_malformed_settings_stops_with_a_warning(self):
        home = self.root / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude" / "settings.json").write_text('{"permissions": {"defaultMode": "bypassPermissions",}}')
        r = self.run_script("do it", *self.repos(1))
        self.assertNotEqual(r.returncode, 0)
        self.assertRegex(r.stderr, r"settings\.json")
        self.assertRegex(r.stderr, r"(?i)unreadable|malformed|cannot be read")
        self.assertEqual(self.calls(), {})

    def test_guard_problems_do_not_stop_a_run_with_an_explicit_mode(self):
        home = self.root / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude" / "settings.json").write_text("{not json")
        r = self.run_script("--permission-mode", "dontAsk", "do it", *self.repos(1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_missing_user_settings_file_is_fine(self):
        r = self.run_script("do it", *self.repos(1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_user_level_other_default_is_fine(self):
        self.write_user_settings("acceptEdits")
        r = self.run_script("do it", *self.repos(1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
