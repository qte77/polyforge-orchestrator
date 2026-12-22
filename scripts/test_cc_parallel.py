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
import time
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
    # Optional scripted edits, keyed by repo folder name: STUB_ACTIONS='{"repo0": [["write", "a", "x"]]}'
    import subprocess
    git = ["git", "-c", "commit.gpgsign=false", "-c", "user.name=t", "-c", "user.email=t@t"]
    for op, *a in json.loads(os.environ.get("STUB_ACTIONS", "{}")).get(name, []):
        if op == "write":
            os.makedirs(os.path.dirname(a[0]) or ".", exist_ok=True)
            open(a[0], "w").write(a[1])
        elif op == "add":
            subprocess.run(["git", "add", "-A"], check=True)
        elif op == "commit":
            subprocess.run(git + ["add", "-A"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", a[0]], check=True)
        elif op == "bulk":
            stem = a[1] if len(a) > 1 else "f"
            for i in range(a[0]):
                os.makedirs("d%d" % (i % 40), exist_ok=True)
                open("d%d/%s%d.txt" % (i % 40, stem, i), "w").write("x\\n")
        elif op == "mv":
            os.makedirs(os.path.dirname(a[1]) or ".", exist_ok=True)
            os.rename(a[0], a[1])
        elif op == "rm":
            os.remove(a[0])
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

    def run_script(self, *args, sleep="0", fail="", raw="", key="test-key", home=None, outdir=True, path=None,
                   actions=None, extra_env=None):
        # HOME points at an empty temp dir so the operator's own settings never leak in.
        env = dict(os.environ, PATH=path or f"{self.bin}:{os.environ['PATH']}", STUB_LOG=str(self.log),
                   STUB_SLEEP=sleep, STUB_FAIL=fail, STUB_RAW=raw,
                   STUB_ACTIONS=json.dumps(actions or {}),
                   HOME=str(home or self.root / "home"))
        env.update(extra_env or {})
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
        self.assertEqual(len(list(self.out.glob("*.json"))) - len(list(self.out.glob("*.check.json"))), 2)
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
        repo = self.git_repo("repo0")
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
        repo = self.git_repo("repo0")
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
        repo = self.git_repo("repo0")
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

    # Independent result check: the script inspects each repo itself after the run.

    GIT = ["git", "-c", "commit.gpgsign=false", "-c", "user.name=t", "-c", "user.email=t@t"]

    def git_repo(self, name, makefile=None, files=None):
        p = self.root / name
        p.mkdir()
        subprocess.run(["git", "init", "-q", str(p)], check=True)
        (p / "README").write_text("hi\n")
        if makefile is not None:
            (p / "Makefile").write_text(makefile)
        for rel, text in (files or {}).items():
            (p / rel).parent.mkdir(parents=True, exist_ok=True)
            (p / rel).write_text(text)
        subprocess.run(self.GIT + ["-C", str(p), "add", "-A"], check=True)
        subprocess.run(self.GIT + ["-C", str(p), "commit", "-q", "-m", "init"], check=True)
        return str(p)

    def evidence(self, name):
        return json.loads((self.out / f"{name}.check.json").read_text())

    def check_column(self, stdout, name):
        m = re.search(rf"^{re.escape(name)}\s+(OK|FAILED)\s+(PASSED|FAILED|FLAGGED|UNVERIFIED|SKIPPED|ERROR)\b", stdout, re.M)
        self.assertIsNotNone(m, stdout)
        return m.group(1), m.group(2)

    def test_clean_noop_run_is_skipped(self):
        repo = self.git_repo("repo0")
        r = self.run_script("do it", repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "SKIPPED"))
        ev = self.evidence("repo0")
        self.assertEqual(ev["check"], "SKIPPED")
        self.assertEqual(ev["changed_files"], [])
        self.assertEqual(ev["head_before"], ev["head_after"])
        self.assertEqual(ev["validate"]["status"], "skipped")
        self.assertEqual((ev["insertions"], ev["deletions"]), (0, 0))

    def test_edit_with_passing_validate_is_passed_and_listed(self):
        repo = self.git_repo("repo0", makefile="validate:\n\t@echo validating-ok\n")
        r = self.run_script("--check-validate", "do it", repo, actions={"repo0": [["write", "src/a.txt", "one\ntwo\n"]]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "PASSED"))
        ev = self.evidence("repo0")
        self.assertEqual(ev["changed_files"], ["src/a.txt"])
        self.assertEqual((ev["insertions"], ev["deletions"]), (2, 0))
        self.assertEqual(ev["protected_paths"], [])
        self.assertEqual(ev["agent_exit"], 0)
        self.assertEqual(ev["validate"]["status"], "ran")
        self.assertEqual(ev["validate"]["exit_code"], 0)
        self.assertIn("validating-ok", ev["validate"]["output_tail"])

    def test_failing_validate_fails_the_check_and_the_exit_status(self):
        lines = "".join(f"\t@echo line{i}\n" for i in range(30))
        repo = self.git_repo("repo0", makefile="validate:\n" + lines + "\t@echo boom; exit 3\n")
        r = self.run_script("--check-validate", "do it", repo, actions={"repo0": [["write", "a.txt", "x\n"]]})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "FAILED"))
        v = self.evidence("repo0")["validate"]
        self.assertEqual((v["status"], v["exit_code"]), ("ran", 2))  # make exits 2 when a recipe fails
        self.assertIn("boom", v["output_tail"])
        self.assertNotIn("line5\n", v["output_tail"])  # only the last 20 lines
        self.assertLessEqual(len(v["output_tail"].splitlines()), 20)

    def test_protected_paths_are_flagged(self):
        cases = {
            "wf": ".github/workflows/ci.yml",
            "settings": ".claude/settings.local.json",
            "mcp": ".mcp.json",
            "lic": "LICENSE.md",
            "licence": "sub/LICENCE",
            "mig": "db/migrations/001_init.sql",
            "owners": ".github/CODEOWNERS",
            "mkf": "Makefile",
            "gnumk": "GNUmakefile",
            "lmk": "makefile",
            "mkfile": "build/rules.mk",
            "copying": "COPYING",
            "actions": ".github/actions/x/action.yml",
            "hooks": ".claude/hooks/pre.sh",
            "gattr": ".gitattributes",
            "gmods": ".gitmodules",
            "ghooks": ".githooks/pre-commit",
            "claudemd": "CLAUDE.md",
            "agentsmd": "AGENTS.md",
            "dep": ".github/dependabot.yml",
            "lowlic": "license",
        }
        repos = [self.git_repo(n) for n in cases]
        r = self.run_script("--jobs", "8", "do it", *repos,
                            actions={n: [["write", path, "x\n"]] for n, path in cases.items()})
        self.assertEqual(r.returncode, len(cases), r.stdout + r.stderr)
        for n, path in cases.items():
            with self.subTest(path=path):
                self.assertEqual(self.check_column(r.stdout, n), ("OK", "FLAGGED"))
                self.assertEqual(self.evidence(n)["protected_paths"], [path])

    def test_unprotected_lookalikes_are_not_flagged_and_unvalidated_changes_are_unverified(self):
        repo = self.git_repo("repo0")
        paths = ["docs/migrations-notes.md", ".github/workflow.yml", "src/settings.json", "NOTLICENSE"]
        r = self.run_script("do it", repo, actions={"repo0": [["write", p, "x\n"] for p in paths]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.evidence("repo0")["protected_paths"], [])
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "UNVERIFIED"))
        self.assertIn("no validation ran", self.evidence("repo0")["reason"])

    def test_flag_takes_second_place_to_failed_validate(self):
        repo = self.git_repo("repo0", makefile="validate:\n\t@exit 1\n")
        r = self.run_script("--check-validate", "do it", repo, actions={"repo0": [["write", ".github/workflows/x.yml", "x\n"]]})
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "FAILED"))
        self.assertEqual(self.evidence("repo0")["protected_paths"], [".github/workflows/x.yml"])

    def test_security_presets_run_no_make_and_fail_on_any_change(self):
        for preset in ("security-all", "security-pr"):
            for label, ops, check, rc in (
                ("untouched", [], "PASSED", 0),
                ("edit", [["write", "a.txt", "x\n"]], "FAILED", 1),
                ("commit", [["write", "a.txt", "x\n"], ["commit", "m"]], "FAILED", 1),
            ):
                with self.subTest(preset=preset, case=label):
                    # Own repo, marker and output dir per subtest, so one failure cannot cascade.
                    name = f"{preset}-{label}"
                    marker = self.root / f"marker-{name}"
                    repo = self.git_repo(name, makefile=f"validate:\n\t@echo ran > {marker}\n")
                    out = self.root / f"out-{name}"
                    r = self.run_script("--output-dir", str(out), "--preset", preset, repo, actions={name: ops}, outdir=False)
                    self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
                    self.assertEqual(self.check_column(r.stdout, name), ("OK", check))
                    self.assertFalse(marker.exists(), "make ran in a security preset")
                    ev = json.loads((out / f"{name}.check.json").read_text())
                    self.assertEqual(ev["preset"], preset)
                    self.assertEqual(ev["validate"]["status"], "skipped")

    def test_security_edit_to_an_already_dirty_file_fails(self):
        repo = self.git_repo("repo0")
        (Path(repo) / "README").write_text("dirty before\n")
        r = self.run_script("--preset", "security-pr", repo, actions={"repo0": [["write", "README", "dirty after\n"]]})
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "FAILED"))

    def test_security_status_change_alone_fails(self):
        # Staging an already-dirty file changes `git status` but not the file's content.
        repo = self.git_repo("repo0")
        (Path(repo) / "README").write_text("dirty\n")
        r = self.run_script("--preset", "security-pr", repo, actions={"repo0": [["add"]]})
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "FAILED"))
        self.assertIn("changed", self.evidence("repo0")["reason"])

    def test_committed_changes_are_listed_with_both_heads(self):
        repo = self.git_repo("repo0")
        r = self.run_script("do it", repo, actions={"repo0": [["write", "n.txt", "a\nb\nc\n"], ["commit", "m"]]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ev = self.evidence("repo0")
        self.assertNotEqual(ev["head_before"], ev["head_after"])
        self.assertEqual(ev["changed_files"], ["n.txt"])
        self.assertEqual(ev["insertions"], 3)

    def test_deletions_and_staged_changes_are_counted(self):
        repo = self.git_repo("repo0")
        r = self.run_script("do it", repo, actions={"repo0": [["rm", "README"], ["write", "s.txt", "x\n"], ["add"]]})
        ev = self.evidence("repo0")
        self.assertEqual(ev["changed_files"], ["README", "s.txt"])
        self.assertEqual((ev["insertions"], ev["deletions"]), (1, 1))

    def test_state_that_was_dirty_before_the_run_is_not_blamed_on_it(self):
        repo = self.git_repo("repo0")
        wf = Path(repo) / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "old.yml").write_text("x\n")
        r = self.run_script("do it", repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ev = self.evidence("repo0")
        self.assertEqual(ev["changed_files"], [])
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "SKIPPED"))

    def test_evidence_is_valid_json_for_awkward_paths(self):
        repo = self.git_repo("repo0", makefile="validate:\n\t@echo 'say \"hi\"'\n")
        weird = ['we"ird name.txt', "back\\slash.txt", ".github/workflows/q\"uote.yml"]
        r = self.run_script("--check-validate", "do it", repo, actions={"repo0": [["write", p, "x\n"] for p in weird]})
        self.assertEqual(self.check_column(r.stdout, "repo0")[1], "FLAGGED")
        ev = self.evidence("repo0")
        self.assertEqual(sorted(ev["changed_files"]), sorted(weird))
        self.assertEqual(ev["protected_paths"], [".github/workflows/q\"uote.yml"])
        self.assertIn('say "hi"', ev["validate"]["output_tail"])

    def test_agent_failure_alone_still_fails_the_run(self):
        repo = self.git_repo("repo0")
        r = self.run_script("do it", repo, fail="repo0")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("FAILED", "SKIPPED"))
        self.assertEqual(self.evidence("repo0")["agent_exit"], 1)

    def test_a_run_failing_both_ways_counts_once(self):
        repo = self.git_repo("repo0", makefile="validate:\n\t@exit 1\n")
        r = self.run_script("--check-validate", "do it", repo, fail="repo0", actions={"repo0": [["write", "a", "x\n"]]})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_non_git_target_is_skipped_not_crashed(self):
        r = self.run_script("do it", *self.repos(1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "SKIPPED"))
        ev = self.evidence("repo0")
        self.assertFalse(ev["git"])
        self.assertIn("not a git repository", ev["reason"])

    def test_validation_is_off_unless_asked_for(self):
        marker = self.root / "marker"
        repo = self.git_repo("repo0", makefile=f"validate:\n\t@echo ran > {marker}\n")
        r = self.run_script("do it", repo, actions={"repo0": [["write", "a.txt", "x\n"]]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(self.evidence("repo0")["validate"]["status"], "skipped")
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "UNVERIFIED"))

    def test_validate_preset_turns_validation_on(self):
        marker = self.root / "marker"
        repo = self.git_repo("repo0", makefile=f"validate:\n\t@echo ran > {marker}\n")
        r = self.run_script("--preset", "validate", repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(marker.exists())
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "PASSED"))

    def test_security_presets_refuse_check_validate(self):
        repo = self.git_repo("repo0")
        for preset in ("security-all", "security-pr"):
            with self.subTest(preset=preset):
                r = self.run_script("--check-validate", "--preset", preset, repo)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("--check-validate", r.stderr)
                self.assertEqual(self.calls(), {})

    def test_validation_runs_with_an_emptied_environment_and_a_time_limit(self):
        seen = self.root / "seen"
        repo = self.git_repo("repo0", makefile=f"validate:\n\t@printf '%s|%s' \"$$ANTHROPIC_API_KEY\" \"$$SOME_OPERATOR_TOKEN\" > {seen}\n")
        r = self.run_script("--check-validate", "do it", repo, extra_env={"SOME_OPERATOR_TOKEN": "s3cret"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(seen.read_text(), "|")
        slow = self.git_repo("repo1", makefile="validate:\n\t@sleep 5\n")
        r = self.run_script("--check-validate", "do it", slow, extra_env={"CHECK_VALIDATE_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        ev = self.evidence("repo1")
        self.assertEqual(ev["check"], "FAILED")
        self.assertIn("timed out", ev["reason"])

    def test_validate_target_is_found_in_the_makefile_make_would_use(self):
        cases = {
            "gnu": ("GNUmakefile", "validate:\n\t@exit 1\n"),
            "low": ("makefile", "validate:\n\t@exit 1\n"),
            "multi": ("Makefile", ".PHONY: validate\nall validate lint:\n\t@exit 1\n"),
        }
        repos = [self.git_repo(n, files={f: text}) for n, (f, text) in cases.items()]
        r = self.run_script("--check-validate", "do it", *repos)
        for n in cases:
            with self.subTest(case=n):
                self.assertEqual(self.check_column(r.stdout, n), ("OK", "FAILED"))
                self.assertEqual(self.evidence(n)["validate"]["status"], "ran")

    def test_phony_line_alone_is_not_a_validate_target(self):
        repo = self.git_repo("repo0", makefile=".PHONY: validate\nall:\n\t@true\n")
        r = self.run_script("--check-validate", "do it", repo, actions={"repo0": [["write", "a", "x\n"]]})
        self.assertEqual(self.evidence("repo0")["validate"]["status"], "skipped")
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "UNVERIFIED"))

    def test_rename_of_a_protected_file_is_flagged(self):
        for label, tail in (("staged", [["add"]]), ("committed", [["commit", "m"]])):
            with self.subTest(label=label):
                name = f"ren-{label}"
                repo = self.git_repo(name, files={".github/workflows/ci.yml": "x\n"})
                r = self.run_script("do it", repo, actions={name: [["mv", ".github/workflows/ci.yml", "ci-old.yml"]] + tail})
                self.assertEqual(self.check_column(r.stdout, name), ("OK", "FLAGGED"))
                ev = self.evidence(name)
                self.assertEqual(ev["protected_paths"], [".github/workflows/ci.yml"])
                self.assertIn("ci-old.yml", ev["changed_files"])

    def marker_script(self, path):
        path.write_text(f"#!/bin/sh\necho ran >> {self.root}/ran-{path.name}\n")
        path.chmod(0o755)
        return self.root / f"ran-{path.name}"

    def test_bare_layout_in_a_non_git_target_does_not_run_its_fsmonitor(self):
        target = self.root / "repo0"
        subprocess.run(["git", "init", "-q", "--bare", str(target)], check=True)
        ran = self.marker_script(self.root / "mon")
        for k, v in (("core.bare", "false"), ("core.worktree", "."), ("core.fsmonitor", str(self.root / "mon"))):
            subprocess.run(["git", "config", "-f", str(target / "config"), k, v], check=True)
        r = self.run_script("--preset", "security-all", str(target), actions={"repo0": [["write", "new.txt", "x\n"]]})
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "FAILED"))
        self.assertEqual(r.returncode, 1)
        self.assertFalse(ran.exists(), "repo-controlled fsmonitor program ran")

    def test_hooks_path_hooks_do_not_run_during_the_check(self):
        home = self.root / "home"
        home.mkdir(exist_ok=True)
        (home / ".gitconfig").write_text("[core]\n\thooksPath = .githooks\n")
        repo = self.git_repo("repo0")
        ran = self.marker_script(Path(repo) / ".githooks_tmp")
        hooks = Path(repo) / ".githooks"
        hooks.mkdir()
        (Path(repo) / ".githooks_tmp").rename(hooks / "post-index-change")
        readme = Path(repo) / "README"
        readme.write_text(readme.read_text())  # same content, new mtime: the index is stat-dirty
        os.utime(readme, (time.time() + 20, time.time() + 20))
        self.run_script("--preset", "security-pr", repo, actions={"repo0": [["write", "README", "hi\n"]]})
        self.assertFalse(ran.exists(), "a hook from the tree ran")

    def test_git_failure_fails_closed(self):
        for args, label in ((("--preset", "security-pr"), "security"), (("do it",), "plain")):
            with self.subTest(label=label):
                name = f"corrupt-{label}"
                repo = self.git_repo(name)
                r = self.run_script(*args, repo, actions={name: [["write", "a.txt", "x\n"], ["write", ".git/index", "garbage"]]})
                self.assertEqual(self.check_column(r.stdout, name), ("OK", "FAILED"))
                self.assertIn("git", self.evidence(name)["reason"])
                self.assertEqual(r.returncode, 1)

    def test_security_non_git_target_fails_with_a_reason(self):
        r = self.run_script("--preset", "security-pr", *self.repos(1))
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "FAILED"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not a git repository", self.evidence("repo0")["reason"])

    def test_security_run_that_writes_an_ignored_file_fails(self):
        repo = self.git_repo("repo0", files={".gitignore": "build/\n"})
        r = self.run_script("--preset", "security-pr", repo, actions={"repo0": [["write", "build/payload.sh", "x\n"]]})
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "FAILED"))

    def test_unreadable_or_empty_evidence_fails_closed(self):
        self.out.mkdir()
        (self.out / "repo0.check.json").mkdir()  # cannot be written
        os.symlink("/dev/null", self.out / "repo1.check.json")  # reads as empty
        repos = [self.git_repo("repo0"), self.git_repo("repo1")]
        r = self.run_script("do it", *repos)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "FAILED"))
        self.assertEqual(self.check_column(r.stdout, "repo1"), ("OK", "ERROR"))

    def test_many_files_and_dash_names_reach_the_evidence(self):
        repo = self.git_repo("repo0")
        names = [f"d{i % 40}/f{i}.txt" for i in range(4000)] + ["--jsonargs", "-n"]
        r = self.run_script("do it", repo, actions={"repo0": [["bulk", 4000], ["write", "--jsonargs", "x\n"], ["write", "-n", "x\n"]]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ev = self.evidence("repo0")
        self.assertEqual(sorted(ev["changed_files"]), sorted(names))
        self.assertEqual(ev["insertions"], 4002)

    def test_file_list_larger_than_one_argument_reaches_the_evidence(self):
        # One command-line argument is capped at 128 KB on Linux; 3000 names of about 60
        # characters exceed it, so the lists must not reach jq as arguments.
        repo = self.git_repo("repo0")
        stem = "some_long_generated_file_name_number_"
        r = self.run_script("do it", repo, actions={"repo0": [["bulk", 3000, stem]]})
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "UNVERIFIED"), r.stdout + r.stderr)
        self.assertEqual(len(self.evidence("repo0")["changed_files"]), 3000)

    def test_huge_validate_output_is_capped(self):
        repo = self.git_repo("repo0", makefile="validate:\n\t@head -c 300000 /dev/zero | tr '\\0' x; echo\n")
        r = self.run_script("--check-validate", "do it", repo)
        self.assertEqual(self.check_column(r.stdout, "repo0"), ("OK", "PASSED"))
        self.assertLessEqual(len(self.evidence("repo0")["validate"]["output_tail"]), 8192)


if __name__ == "__main__":
    unittest.main()
