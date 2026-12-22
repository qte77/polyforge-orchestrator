"""Tests for merge_check.py: whole runs against a stub `gh`, which logs every call.

Run from the repo root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

The stub never calls GitHub. Fixtures use a made-up owner (acme) and made-up ids.
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

SCRIPT = Path(__file__).parent / "merge_check.py"
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "f" * 40
BASE_SHA = "a" * 40
TIP = "b" * 40
API = "repos/acme/widget"
PR = f"{API}/pulls/7"
RULES = f"{API}/rules/branches/main?per_page=100&page=1"
RULESET = f"{API}/rulesets/11"
RUNS = f"{API}/commits/{SHA}/check-runs?per_page=100&page=1"
STATUS = f"{API}/commits/{SHA}/status?per_page=100&page=1"
WFRUNS = f"{API}/actions/runs?head_sha={SHA}&per_page=100&page=1"
JOBS = f"{API}/actions/runs/501/jobs?per_page=1"
COMPARE = f"{API}/compare/main...{SHA}?per_page=1"
FILES = f"{PR}/files?per_page=100&page=1"
COMMITS = f"{PR}/commits?per_page=100&page=1"
VIEW = "pr view"

STUB = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys
    fix = os.environ["FIX"]
    a = sys.argv[1:]
    with open(os.path.join(fix, "calls.jsonl"), "a") as f:
        f.write(json.dumps({"args": a, "token": bool({"GH_TOKEN", "GITHUB_TOKEN"} & set(os.environ))}) + "\\n")
    routes = json.load(open(os.path.join(fix, "routes.json")))
    if a[:2] == ["pr", "view"]:
        key = "pr view"
    elif a[:3] == ["api", "--method", "GET"]:
        key = a[3]
    else:
        sys.exit(1)
    if key not in routes:
        sys.exit(1)
    body = routes[key]
    if isinstance(body, dict) and "__seq__" in body:
        seen = os.path.join(fix, "seq-%d" % list(routes).index(key))
        n = int(open(seen).read()) if os.path.exists(seen) else 0
        open(seen, "w").write(str(n + 1))
        body = body["__seq__"][min(n, len(body["__seq__"]) - 1)]
    sys.stdout.write(body if isinstance(body, str) else json.dumps(body))
    """)


def pr_body(**over):
    pr = {"number": 7, "state": "open", "draft": False, "title": "feat: add a thing", "body": "Adds it.",
          "head": {"sha": SHA, "ref": "feat/thing", "repo": {"full_name": "acme/widget"}},
          "base": {"ref": "main", "sha": BASE_SHA,
                   "repo": {"default_branch": "main", "full_name": "acme/widget"}},
          "user": {"login": "dev", "type": "User"},
          "mergeable": True, "mergeable_state": "clean", "changed_files": 1, "commits": 1}
    for key, value in over.items():
        # head and base are merged, so a test changes one field and keeps the rest.
        pr[key] = {**pr[key], **value} if key in ("head", "base") else value
    return pr


def rsc(*checks, ruleset=11, app=900):
    pin = {} if app is None else {"integration_id": app}
    return {"type": "required_status_checks", "ruleset_id": ruleset,
            "parameters": {"required_status_checks": [{"context": c, **pin} for c in checks]}}


def statuses(*pairs):
    return listing("statuses", *[{"context": c, "state": s} for c, s in pairs])


def pull_rule(approvals=0, extra=True):
    return {"type": "pull_request", "ruleset_id": 11,
            "parameters": {"required_approving_review_count": approvals,
                           "require_extra_approval_for_unattributed_changes": extra}}


def run(name, conclusion="success", status="completed", app=900):
    return {"name": name, "status": status, "conclusion": conclusion, "app": {"id": app}}


def ago(hours):
    """A GitHub timestamp that many hours before the real clock; the gate takes no clock override."""
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def queued(**times):
    return {**run("lint", None, "queued"), **times}


def listing(key, *items):
    return {"total_count": len(items), key: list(items)}


def green():
    """Every route of a PR that is ready to merge."""
    return {
        PR: pr_body(),
        RULES: [pull_rule(), rsc("lint")],
        RULESET: {"id": 11, "enforcement": "active", "bypass_actors": [],
                  "current_user_can_bypass": "never"},
        RUNS: listing("check_runs", run("lint")),
        STATUS: {"state": "pending", **listing("statuses")},
        WFRUNS: listing("workflow_runs", {"id": 501, "name": "ci", "status": "completed"}),
        JOBS: listing("jobs", {"id": 1}),
        COMPARE: {"behind_by": 0, "base_commit": {"sha": TIP}},
        FILES: [{"filename": "src/a.py", "status": "modified"}],
        COMMITS: [{"commit": {"message": "feat: add a thing"}, "author": {"type": "User"}}],
        VIEW: {"closingIssuesReferences": []},
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.fix, self.bin = root / "fix", root / "bin"
        self.fix.mkdir()
        self.bin.mkdir()
        (self.bin / "gh").write_text(STUB)
        (self.bin / "gh").chmod(0o755)

    def run_script(self, routes, args=("acme/widget", "7", SHA), script=SCRIPT):
        for old in self.fix.iterdir():
            old.unlink()
        (self.fix / "routes.json").write_text(json.dumps(routes))
        env = {**os.environ, "FIX": str(self.fix), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "GH_TOKEN": "x", "GITHUB_TOKEN": "y"}
        return subprocess.run([sys.executable, str(script), "--retry-delay", "0", *args],
                              capture_output=True, text=True, env=env, timeout=60)

    def calls(self):
        path = self.fix / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def rows(self, p):
        return [line.split("\t") for line in p.stdout.splitlines()[1:]]

    def verdicts(self, p):
        return [r[3] for r in self.rows(p) if r[2] == "verdict"]

    def assert_ready(self, routes):
        p = self.run_script(routes)
        self.assertEqual((p.returncode, self.verdicts(p)), (0, ["ready"]), p.stdout + p.stderr)
        return p

    def assert_owner(self, routes, check, status, detail=""):
        p = self.run_script(routes)
        self.assertEqual((p.returncode, self.verdicts(p)), (1, ["owner"]), p.stdout + p.stderr)
        hits = [r for r in self.rows(p) if r[2] == check and r[3] == status and detail in r[4]]
        self.assertTrue(hits, f"no {check}/{status}/{detail!r} row in:\n{p.stdout}{p.stderr}")
        return p


class FailClosedTest(Base):
    def test_green_pr_is_ready_and_names_the_sha_to_pin(self):
        p = self.assert_ready(green())
        self.assertEqual(p.stdout.splitlines()[0], "repo\tpr\tcheck\tstatus\tdetail")
        self.assertIn(f"pin the merge to {SHA}", self.rows(p)[-1][4])

    def test_any_failed_garbled_or_empty_response_goes_to_owner(self):
        for route in green():
            for bad in ("missing", "not json", {}, "null"):
                with self.subTest(route=route, bad=bad):
                    routes = green()
                    if bad == "missing":
                        del routes[route]
                    else:
                        routes[route] = bad
                    p = self.run_script(routes)
                    self.assertEqual((p.returncode, self.verdicts(p)), (1, ["owner"]), p.stdout + p.stderr)

    def test_no_gh_at_all_goes_to_owner(self):
        (self.bin / "gh").write_text("#!/bin/sh\nexit 1\n")
        p = self.run_script(green())
        self.assertEqual((p.returncode, self.verdicts(p)), (1, ["owner"]), p.stdout + p.stderr)

    def test_only_read_calls_and_no_token_in_the_child_env(self):
        self.assert_ready(green())
        calls = self.calls()
        self.assertTrue(calls)
        for call in calls:
            args = call["args"]
            self.assertFalse(call["token"], args)
            if args[0] == "api":
                self.assertEqual(args[1:3], ["--method", "GET"], args)
                self.assertFalse([a for a in args[3:] if a.startswith(("-f", "-F", "--input", "--field",
                                                                       "--raw-field", "-X", "--method"))], args)
            else:
                self.assertIn(args[:2], (["pr", "view"], ["pr", "list"]), args)

    def test_usage_errors_exit_2_without_any_call(self):
        for args in (("acme/widget", "7", SHA[:12]), ("acme/widget", "7", "z" * 40),
                     ("acme/widget", "x", SHA), ("acme", "7", SHA), ("acme/..", "7", SHA),
                     ("acme/widget", "7"), ("acme/widget", "7", SHA, "acme/widget")):
            with self.subTest(args=args):
                p = self.run_script(green(), args=args)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertEqual(self.calls(), [])

    def test_two_prs_one_bad_exits_1(self):
        p = self.run_script(green(), args=("acme/widget", "7", SHA, "acme/widget", "8", SHA))
        self.assertEqual((p.returncode, self.verdicts(p)), (1, ["ready", "owner"]), p.stdout + p.stderr)


class HeadTest(Base):
    def test_head_moved_since_review(self):
        routes = green()
        routes[PR] = pr_body(head={"sha": OTHER})
        self.assert_owner(routes, "head", "failed", OTHER)

    def test_head_or_base_moving_during_the_run(self):
        for later in (pr_body(head={"sha": OTHER}),
                      pr_body(base={"ref": "dev"})):
            routes = green()
            routes[PR] = {"__seq__": [pr_body(), later]}
            self.assert_owner(routes, "recheck", "failed")

    def test_base_sha_or_base_tip_moving_during_the_run(self):
        routes = green()
        routes[PR] = {"__seq__": [pr_body(), pr_body(base={"sha": OTHER})]}
        self.assert_owner(routes, "recheck", "failed", "head or base moved while checking; run again")
        routes = green()
        routes[COMPARE] = {"__seq__": [green()[COMPARE], {"behind_by": 1, "base_commit": {"sha": OTHER}}]}
        self.assert_owner(routes, "recheck", "failed", "head or base moved while checking; run again")

    def test_recheck_names_what_it_compared(self):
        p = self.assert_ready(green())
        self.assertIn("head, base branch, base SHA and base tip unchanged",
                      [r[4] for r in self.rows(p) if r[2] == "recheck"])

    def test_recheck_without_a_base_tip_is_not_checked(self):
        routes = green()
        routes[COMPARE] = {"behind_by": 0}
        self.assert_owner(routes, "recheck", "not-checked")

    def test_a_fork_head_goes_to_owner(self):
        for repo, word in (({"full_name": "someone/widget"}, "someone/widget"), (None, "gone or unreadable"),
                           ({}, "gone or unreadable")):
            routes = green()
            routes[PR] = pr_body(head={"repo": repo})
            self.assert_owner(routes, "fork", "failed", word)

    def test_author_is_listed_and_a_missing_one_goes_to_owner(self):
        p = self.assert_ready(green())
        self.assertIn(["acme/widget", "7", "author", "info", "dev"], self.rows(p))
        routes = green()
        routes[PR] = pr_body(user={"login": "a\tb\nverdict", "type": "User"})
        p = self.assert_ready(routes)
        self.assertIn(["acme/widget", "7", "author", "info", "a b verdict"], self.rows(p))
        for user in (None, {"type": "User"}, {"login": None, "type": "User"}):
            routes = green()
            routes[PR] = pr_body(user=user)
            self.assert_owner(routes, "author", "not-checked")

    def test_closed_or_draft(self):
        for over, word in (({"state": "closed"}, "closed"), ({"draft": True}, "draft")):
            routes = green()
            routes[PR] = pr_body(**over)
            self.assert_owner(routes, "state", "failed", word)


class RequiredChecksTest(Base):
    def test_absent_names_the_owner_action(self):
        routes = green()
        routes[RUNS] = listing("check_runs")
        self.assert_owner(routes, "required-check", "absent", "enable the app or re-run")

    def test_pending_and_failed_are_kept_apart(self):
        for check, status in ((run("lint", None, "in_progress"), "pending"), (run("lint", "failure"), "failed"),
                              (run("lint", "cancelled"), "failed"), (run("lint", "action_required"), "failed")):
            routes = green()
            routes[RUNS] = listing("check_runs", check)
            self.assert_owner(routes, "required-check", status, "lint")

    def pending_detail(self, routes):
        p = self.assert_owner(routes, "required-check", "pending", "lint")
        return next(r[4] for r in self.rows(p) if r[2] == "required-check")

    def test_a_young_pending_check_shows_its_age(self):
        for times in ({"started_at": ago(2)}, {"started_at": None, "created_at": ago(2)}):
            routes = green()
            routes[RUNS] = listing("check_runs", queued(**times))
            detail = self.pending_detail(routes)
            self.assertIn("pending for 2h", detail)
            self.assertNotIn("enable the app or re-run", detail)

    def test_an_old_pending_check_names_the_owner_action(self):
        routes = green()
        routes[RUNS] = listing("check_runs", queued(started_at=ago(7)))
        detail = self.pending_detail(routes)
        self.assertIn("pending for 7h", detail)
        self.assertIn("over 6h; owner: enable the app or re-run", detail)

    def test_the_oldest_pending_report_sets_the_age(self):
        routes = green()
        routes[RULES] = [pull_rule(), rsc("lint", app=None)]
        routes[RUNS] = listing("check_runs", queued(started_at=ago(1)))
        routes[STATUS] = listing("statuses", {"context": "lint", "state": "pending", "created_at": ago(9)})
        self.assertIn("pending for 9h", self.pending_detail(routes))

    def test_a_pending_check_of_unknown_age_names_the_owner_action(self):
        for times in ({}, {"started_at": None}, {"started_at": "soon"}, {"started_at": 5},
                      {"started_at": "2020-01-01T00:00:00"}, {"started_at": ago(-2)}):
            with self.subTest(times=times):
                routes = green()
                routes[RUNS] = listing("check_runs", queued(**times), queued(started_at=ago(1)))
                self.assertIn("age unknown; owner: enable the app or re-run", self.pending_detail(routes))

    def test_neutral_and_skipped_count_as_green(self):
        for conclusion in ("neutral", "skipped"):
            routes = green()
            routes[RUNS] = listing("check_runs", run("lint", conclusion))
            self.assert_ready(routes)

    def test_commit_status_counts_when_the_rule_names_no_app(self):
        routes = green()
        routes[RULES] = [pull_rule(), rsc("lint", app=None)]
        routes[RUNS] = listing("check_runs")
        routes[STATUS] = listing("statuses", {"context": "lint", "state": "success"})
        self.assert_ready(routes)
        for state, status in (("pending", "pending"), ("error", "failed"), ("failure", "failed")):
            routes[STATUS] = listing("statuses", {"context": "lint", "state": state})
            self.assert_owner(routes, "required-check", status)

    def test_a_check_run_from_another_app_does_not_satisfy_the_rule(self):
        routes = green()
        routes[RUNS] = listing("check_runs", run("lint", app=901))
        self.assert_owner(routes, "required-check", "absent", "another app")

    def test_commit_status_does_not_satisfy_an_app_pinned_rule(self):
        routes = green()
        routes[RUNS] = listing("check_runs")
        routes[STATUS] = statuses(("lint", "success"))
        self.assert_owner(routes, "required-check", "absent", "commit status of that name does not count")
        routes[RUNS] = listing("check_runs", run("lint"))
        p = self.assert_ready(routes)
        self.assertIn("commit status of that name does not count", p.stdout)

    def test_a_failed_report_of_the_name_that_does_not_count_still_goes_to_owner(self):
        for route, value in ((STATUS, statuses(("lint", "failure"))),
                             (RUNS, listing("check_runs", run("lint"), run("lint", "failure", app=901)))):
            routes = green()
            routes[route] = value
            self.assert_owner(routes, "other-check", "failed", "lint")

    def test_two_reports_under_one_required_name_take_the_worst(self):
        routes = green()
        routes[RULES] = [pull_rule(), rsc("lint", app=None)]
        for state, status in (("failure", "failed"), ("pending", "pending")):
            routes[STATUS] = statuses(("lint", state))
            self.assert_owner(routes, "required-check", status, "lint")
        routes = green()
        for second, status in ((run("lint", "failure"), "failed"), (run("lint", None, "queued"), "pending")):
            for pair in ((run("lint"), second), (second, run("lint"))):
                routes[RUNS] = listing("check_runs", *pair)
                self.assert_owner(routes, "required-check", status, "lint")
        routes[RUNS] = listing("check_runs", run("lint", None, "queued"), run("lint", "failure"))
        self.assert_owner(routes, "required-check", "failed", "lint")

    def test_stale_and_timed_out_are_failures(self):
        for conclusion in ("stale", "timed_out"):
            routes = green()
            routes[RUNS] = listing("check_runs", run("lint", conclusion))
            self.assert_owner(routes, "required-check", "failed", conclusion)

    def test_failed_commit_status_that_is_not_required(self):
        routes = green()
        routes[STATUS] = statuses(("extra", "failure"))
        self.assert_owner(routes, "other-check", "failed", "extra")

    def test_check_runs_are_paged(self):
        routes = green()
        routes[RUNS] = {"total_count": 101, "check_runs": [run(f"x{i}") for i in range(100)]}
        routes[RUNS.replace("&page=1", "&page=2")] = {"total_count": 101, "check_runs": [run("lint")]}
        self.assert_ready(routes)
        routes[RUNS.replace("&page=1", "&page=2")] = {"total_count": 101, "check_runs": []}
        self.assert_owner(routes, "required-check", "not-checked")

    def test_rules_are_paged(self):
        routes = green()
        routes[RULES] = [pull_rule()] + [{"type": "deletion", "ruleset_id": 11}] * 99
        routes[RULES.replace("&page=1", "&page=2")] = [rsc("build")]
        self.assert_owner(routes, "required-check", "absent", "build")

    def test_no_required_checks_rule_is_not_checked(self):
        for rules in ([pull_rule()], [], [pull_rule(), rsc()]):
            routes = green()
            routes[RULES] = rules
            self.assert_owner(routes, "required-check", "not-checked")

    def test_rules_come_from_the_base_branch(self):
        routes = green()
        routes[PR] = pr_body(base={"ref": "release/2"})
        self.assert_owner(routes, "base", "failed", "release/2")
        self.assertTrue([c for c in self.calls()
                         if c["args"][-1] == f"{API}/rules/branches/release%2F2?per_page=100&page=1"])

    def test_failed_or_pending_check_that_is_not_required(self):
        for check, status in ((run("extra", "failure"), "failed"), (run("extra", None, "queued"), "pending")):
            routes = green()
            routes[RUNS] = listing("check_runs", run("lint"), check)
            self.assert_owner(routes, "other-check", status, "extra")

    def test_workflow_run_with_zero_jobs(self):
        routes = green()
        routes[JOBS] = listing("jobs")
        self.assert_owner(routes, "workflow-runs", "failed", "zero jobs")
        routes[WFRUNS] = listing("workflow_runs", {"id": 501, "name": "ci", "status": "queued"})
        self.assert_owner(routes, "workflow-runs", "pending", "zero jobs")


class BranchTest(Base):
    def test_behind_the_base(self):
        routes = green()
        routes[COMPARE] = {"behind_by": 3, "base_commit": {"sha": TIP}}
        self.assert_owner(routes, "behind", "failed", "3 commits behind main")

    def test_unknown_mergeable_is_retried_then_goes_to_owner(self):
        unknown = pr_body(mergeable=None, mergeable_state="unknown")
        routes = green()
        routes[PR] = unknown
        self.assert_owner(routes, "mergeable", "not-checked", "UNKNOWN")
        self.assertGreater(len([c for c in self.calls() if c["args"][-1] == PR]), 3)
        routes[PR] = {"__seq__": [unknown, unknown, pr_body()]}
        self.assert_ready(routes)

    def test_conflicts_and_blocked(self):
        for over in ({"mergeable": False, "mergeable_state": "dirty"}, {"mergeable_state": "blocked"},
                     {"mergeable_state": "unstable"}):
            routes = green()
            routes[PR] = pr_body(**over)
            self.assert_owner(routes, "mergeable", "failed", over["mergeable_state"])


class ProtectedPathsTest(Base):
    def test_hit_by_either_name_ignoring_case(self):
        for entry in ({"filename": ".github/workflows/ci.yml"}, {"filename": "sub/license.txt"},
                      {"filename": "docs/x.md", "previous_filename": "Claude.md"}):
            routes = green()
            routes[FILES] = [entry]
            self.assert_owner(routes, "protected-paths", "protected")

    def test_the_gates_own_files_are_protected(self):
        for path in ("scripts/merge_check.py", "scripts/test_merge_check.py", "scripts/cc-parallel.sh",
                     "scripts/test_cc_parallel.py", "scripts/actions_policy.py", "config/actions-policy.json"):
            with self.subTest(path=path):
                routes = green()
                routes[FILES] = [{"filename": path, "status": "modified"}]
                self.assert_owner(routes, "protected-paths", "protected", path)

    def test_file_count_that_differs_from_the_pr(self):
        routes = green()
        routes[PR] = pr_body(changed_files=2)
        self.assert_owner(routes, "protected-paths", "not-checked", "1 of 2")

    def test_files_are_paged(self):
        routes = green()
        routes[PR] = pr_body(changed_files=101)
        routes[FILES] = [{"filename": f"src/{i}.py"} for i in range(100)]
        routes[FILES.replace("&page=1", "&page=2")] = [{"filename": "Makefile"}]
        self.assert_owner(routes, "protected-paths", "protected", "Makefile")

    def test_list_is_the_one_in_cc_parallel(self):
        import merge_check
        text = (SCRIPT.parent / "cc-parallel.sh").read_text()
        block = text.split("PROTECTED_PATTERNS=(\n", 1)[1].split("\n)", 1)[0]
        bash = subprocess.run(["bash", "-c", f"a=(\n{block}\n); printf '%s\\n' \"${{a[@]}}\""],
                              capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(merge_check.protected_patterns(), bash)
        self.assertIn("*/.github/workflows/*", bash)

    def test_no_readable_list_goes_to_owner(self):
        lone = Path(self.tmp.name) / "lone"
        lone.mkdir()
        (lone / "merge_check.py").write_text(SCRIPT.read_text())
        for source in (None, "PROTECTED_PATTERNS=(\n)\n", "PROTECTED_PATTERNS=(\n  $EXTRA\n)\n"):
            if source is not None:
                (lone / "cc-parallel.sh").write_text(source)
            p = self.run_script(green(), script=lone / "merge_check.py")
            self.assertEqual((p.returncode, self.verdicts(p)), (1, ["owner"]), p.stdout + p.stderr)
            self.assertIn("protected-paths\tnot-checked", p.stdout)


class RulesetTest(Base):
    def ruleset(self, **over):
        detail = {"id": 11, "bypass_actors": [], "current_user_can_bypass": "never"}
        detail.update(over)
        return {k: v for k, v in detail.items() if v is not None}

    def test_bypass_actors_hidden_from_this_token_is_not_checked(self):
        routes = green()
        routes[RULESET] = self.ruleset(bypass_actors=None)
        p = self.assert_owner(routes, "bypass", "not-checked", "write access")
        self.assertNotIn("no bypass actors", p.stdout)

    def test_any_bypass(self):
        actor = {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}
        for over, word in (({"bypass_actors": [actor]}, "RepositoryRole"),
                           ({"current_user_can_bypass": "pull_requests_only"}, "pull_requests_only")):
            routes = green()
            routes[RULESET] = self.ruleset(**over)
            self.assert_owner(routes, "bypass", "bypass", word)

    def test_a_response_for_another_ruleset_is_not_checked(self):
        routes = green()
        routes[RULESET] = self.ruleset(id=99)
        self.assert_owner(routes, "bypass", "not-checked", "another ruleset")

    def test_every_ruleset_of_the_base_branch_is_read(self):
        routes = green()
        routes[RULES] = [pull_rule(), rsc("lint", ruleset=12)]
        self.assert_owner(routes, "bypass", "not-checked", "12")

    def test_extra_approval_for_unattributed_changes(self):
        routes = green()
        routes[RULES] = [pull_rule(approvals=1), rsc("lint")]
        self.assert_ready(routes)
        routes[COMMITS] = [{"commit": {"message": "x"}, "author": None}]
        self.assert_owner(routes, "extra-approval", "may-apply")
        routes[COMMITS] = green()[COMMITS]
        routes[PR] = pr_body(user={"login": "helper", "type": "Bot"})
        self.assert_owner(routes, "extra-approval", "may-apply", "Bot")
        routes[RULES] = [pull_rule(approvals=0), rsc("lint")]
        self.assert_ready(routes)

    def test_extra_approval_parameter_missing_is_not_checked(self):
        routes = green()
        rule = pull_rule()
        del rule["parameters"]["require_extra_approval_for_unattributed_changes"]
        routes[RULES] = [rule, rsc("lint")]
        self.assert_owner(routes, "extra-approval", "not-checked")


class ClosingTest(Base):
    def test_linked_and_keyword_issues_are_listed_without_blocking(self):
        routes = green()
        routes[PR] = pr_body(title="fix: it, closes #3",
                             body="Resolved: https://github.com/acme/other/issues/4")
        routes[COMMITS] = [{"commit": {"message": "x\n\nFixes acme/widget#5"}, "author": {"type": "User"}}]
        routes[VIEW] = {"closingIssuesReferences": [
            {"number": 6, "url": "https://github.com/acme/widget/issues/6"}]}
        p = self.assert_ready(routes)
        listed = " ".join(r[4] for r in self.rows(p) if r[2] == "closes")
        for ref in ("#3", "acme/other/issues/4", "acme/widget#5", "issues/6"):
            self.assertIn(ref, listed)

    def test_a_negated_keyword_still_closes_and_goes_to_owner(self):
        for body in ("This does not close #9.", "It doesn't fix #9", "Never resolves #9", "We cannot close #9"):
            routes = green()
            routes[PR] = pr_body(body=body)
            self.assert_owner(routes, "closes", "negated", "#9")

    def test_commit_count_that_differs_from_the_pr(self):
        routes = green()
        routes[PR] = pr_body(commits=300)
        self.assert_owner(routes, "closing-issues", "not-checked", "1 of 300")


class SanitiseTest(Base):
    def test_untrusted_text_cannot_forge_rows_or_columns(self):
        forged = "x\nacme/widget\t7\tverdict\tready\r\x1b[2J\u2028\u202e"
        routes = green()
        routes[RUNS] = listing("check_runs", run("lint"), run(forged, "failure"))
        routes[FILES] = [{"filename": f"{forged}/Makefile"}]
        p = self.run_script(routes)
        self.assertEqual(self.verdicts(p), ["owner"])
        for line in p.stdout.splitlines():
            self.assertEqual(line.count("\t"), 4, repr(line))
        for char in ("\r", "\x1b", "\u2028", "\u202e"):
            self.assertNotIn(char, p.stdout)


if __name__ == "__main__":
    unittest.main()
