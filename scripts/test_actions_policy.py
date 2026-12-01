"""Tests for actions_policy.py: the ref and required-check helpers, and a whole run against a stub `gh`.

Run from the repo root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

The stub never calls GitHub. Fixtures use a made-up owner (acme).
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import actions_policy as ap  # noqa: E402

SCRIPT = Path(__file__).parent / "actions_policy.py"
SHA = "0123456789abcdef0123456789abcdef01234567"
POLICY = {"default_workflow_permissions": "read", "required_checks": ["CodeFactor"]}


class ParseUsesTest(unittest.TestCase):
    def test_forms_quotes_and_comments(self):
        text = textwrap.dedent(f"""\
            jobs:
              a:
                uses: acme/shared/.github/workflows/ci.yml@{SHA}
              b:
                steps:
                  - uses: actions/checkout@v4  # pinned later
                  - name: x
                    uses: "acme/tool@{SHA}"
                  - uses: './local-action'
                  # - uses: old/action@v1
                  - run: echo "uses: not/a-ref@v1"
            """)
        self.assertEqual(ap.parse_uses(text), [
            f"acme/shared/.github/workflows/ci.yml@{SHA}",
            "actions/checkout@v4",
            f"acme/tool@{SHA}",
            "./local-action",
        ])


class PinnedTest(unittest.TestCase):
    def test_remote_refs(self):
        self.assertTrue(ap.is_pinned(f"actions/checkout@{SHA}"))
        self.assertTrue(ap.is_pinned(f"acme/shared/.github/workflows/ci.yml@{SHA}"))
        self.assertTrue(ap.is_pinned(f"acme/tool/sub@{SHA.upper()}"))
        for ref in ("actions/checkout@v4", "actions/checkout@main", "actions/checkout@0123456",
                    "actions/checkout", f"actions/checkout@{SHA}0"):
            with self.subTest(ref=ref):
                self.assertFalse(ap.is_pinned(ref))

    def test_docker_refs_need_a_digest(self):
        self.assertTrue(ap.is_pinned("docker://alpine@sha256:" + "a" * 64))
        self.assertFalse(ap.is_pinned("docker://alpine:3.20"))

    def test_kind(self):
        self.assertEqual(ap.ref_kind("./x"), "local")
        self.assertEqual(ap.ref_kind("docker://alpine:3"), "docker")
        self.assertEqual(ap.ref_kind("actions/checkout@v4"), "remote")
        self.assertEqual(ap.ref_kind("${{ matrix.action }}"), "expression")


def rsc(*contexts):
    return {"type": "required_status_checks", "ruleset_id": 1,
            "parameters": {"required_status_checks": [{"context": c} for c in contexts]}}


class RequiredChecksTest(unittest.TestCase):
    def test_all_named_checks_required_is_clean(self):
        self.assertEqual(ap.required_check_findings([rsc("CodeFactor", "CodeQL")], ["CodeFactor"]), [])

    def test_contexts_from_several_rulesets_are_merged(self):
        rules = [rsc("CodeQL"), {"type": "pull_request"}, rsc("CodeFactor")]
        self.assertEqual(ap.required_check_findings(rules, ["CodeFactor", "CodeQL"]), [])

    def test_missing_context_is_drift(self):
        self.assertEqual(ap.required_check_findings([rsc("CodeQL")], ["CodeFactor"]),
                         [("drift", "CodeFactor is not a required check")])

    def test_rules_without_a_status_check_rule_is_drift(self):
        self.assertEqual(ap.required_check_findings([{"type": "pull_request"}], ["CodeFactor"]),
                         [("drift", "no required status checks rule")])

    def test_no_rules_at_all_is_not_checked(self):
        self.assertEqual(ap.required_check_findings([], ["CodeFactor"]), [(
            "not-checked",
            "no ruleset applies to the default branch; classic branch protection is not read")])


STUB = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys
    fix = os.environ["FIX"]
    a = sys.argv[1:]
    with open(os.path.join(fix, "calls.jsonl"), "a") as f:
        f.write(json.dumps(a) + "\\n")
    if a[:2] == ["repo", "list"]:
        p = os.path.join(fix, "repos.json")
        if not os.path.exists(p):
            sys.exit(1)
        sys.stdout.write(open(p).read())
        sys.exit(0)
    if a[:1] == ["api"]:
        routes = json.load(open(os.path.join(fix, "routes.json")))
        path = [x for x in a[1:] if not x.startswith("-") and x not in ("GET",) and ":" not in x][0]
        if path not in routes:
            sys.exit(1)
        body = routes[path]
        sys.stdout.write(body if isinstance(body, str) else json.dumps(body))
        sys.exit(0)
    sys.exit(1)
    """)

CLEAN_WF = f"jobs:\n  t:\n    steps:\n      - uses: actions/checkout@{SHA}\n"


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fix, self.bin = root / "fix", root / "bin"
        self.fix.mkdir()
        self.bin.mkdir()
        (self.bin / "gh").write_text(STUB)
        (self.bin / "gh").chmod(0o755)
        self.policy = root / "policy.json"
        self.policy.write_text(json.dumps(POLICY))
        self.routes = {}
        self.branches = {}

    def tearDown(self):
        self.tmp.cleanup()

    def add_repo(self, name, wf=None, rules=None, files=None, branch="main"):
        base = f"repos/acme/{name}"
        self.branches[name] = branch
        self.routes[f"{base}/actions/permissions/workflow"] = wf or {
            "default_workflow_permissions": "read", "can_approve_pull_request_reviews": False}
        self.routes[f"{base}/rules/branches/{branch}"] = [rsc("CodeFactor")] if rules is None else rules
        files = {".github/workflows/ci.yml": CLEAN_WF} if files is None else files
        self.routes[f"{base}/git/trees/{branch}?recursive=1"] = {
            "truncated": False, "tree": [{"path": p, "type": "blob"} for p in files]}
        for p, text in files.items():
            self.routes[f"{base}/contents/{p}?ref={branch}"] = text

    def run_script(self, *args, repos=None):
        if repos is not None:
            (self.fix / "repos.json").write_text(json.dumps(
                [{"name": n, "defaultBranchRef": {"name": self.branches.get(n, "main")}} for n in repos]))
        (self.fix / "routes.json").write_text(json.dumps(self.routes))
        env = dict(os.environ, FIX=str(self.fix), PATH=f"{self.bin}:{os.environ['PATH']}")
        return subprocess.run([sys.executable, "-I", str(SCRIPT), "--owner", "acme", "--policy",
                               str(self.policy), *args], capture_output=True, text=True, env=env,
                              timeout=60)

    def calls(self):
        return [json.loads(ln) for ln in (self.fix / "calls.jsonl").read_text().splitlines()]

    def rows(self, r):
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0], "repo\tcheck\tstatus\tdetail")
        return [ln.split("\t") for ln in lines[1:]]

    def test_every_call_is_a_read(self):
        self.add_repo("clean")
        self.add_repo("loose", wf={"default_workflow_permissions": "write"}, rules=[])
        self.run_script(repos=["clean", "loose"])
        calls = self.calls()
        self.assertTrue(calls)
        for c in calls:
            with self.subTest(call=c):
                if c[0] == "api":
                    self.assertEqual(c[1:3], ["--method", "GET"])
                    for flag in ("-f", "-F", "--field", "--raw-field", "--input", "-X"):
                        self.assertNotIn(flag, c)
                else:
                    self.assertEqual(c[:2], ["repo", "list"])
                    for flag in ("--visibility", "--no-archived", "--source"):
                        self.assertIn(flag, c)
                    self.assertEqual(c[c.index("--visibility") + 1], "public")

    def test_clean_estate_exits_0_with_header_only(self):
        self.add_repo("clean")
        r = self.run_script(repos=["clean"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows(r), [])

    def test_drift_rows_and_exit_1(self):
        wf = (f"jobs:\n  t:\n    steps:\n      - uses: actions/checkout@v4\n"
              f"      - uses: other/tool@{SHA}\n      - uses: ./local\n")
        self.add_repo("loose", files={".github/workflows/ci.yml": wf},
                      wf={"default_workflow_permissions": "write",
                          "can_approve_pull_request_reviews": True},
                      rules=[rsc("CodeQL")])
        r = self.run_script(repos=["loose"])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(sorted(self.rows(r)), sorted([
            ["loose", "uses-pin", "drift", ".github/workflows/ci.yml: actions/checkout@v4"],
            ["loose", "token", "drift", "default_workflow_permissions is write; policy: read"],
            ["loose", "required-checks", "drift", "CodeFactor is not a required check"],
        ]))

    def test_no_ruleset_is_reported_not_skipped(self):
        self.add_repo("bare", rules=[])
        r = self.run_script(repos=["bare"])
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.rows(r), [["bare", "required-checks", "not-checked",
                                         "no ruleset applies to the default branch; classic branch"
                                         " protection is not read"]])

    def test_rules_are_read_for_the_default_branch(self):
        self.add_repo("old", branch="master")
        r = self.run_script(repos=["old"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(["api", "--method", "GET", "repos/acme/old/rules/branches/master"], self.calls())

    def test_failed_fetch_is_unknown_not_clean(self):
        for endpoint, check in (("actions/permissions/workflow", "token"),
                                ("rules/branches/main", "required-checks")):
            with self.subTest(endpoint=endpoint):
                self.routes = {}
                self.add_repo("flaky")
                del self.routes[f"repos/acme/flaky/{endpoint}"]
                r = self.run_script(repos=["flaky"])
                self.assertEqual(r.returncode, 1)
                self.assertEqual(self.rows(r), [["flaky", check, "unknown", f"could not read {endpoint}"]])
                self.assertIn("warning", r.stderr)

    def test_expression_ref_is_unknown(self):
        wf = "jobs:\n  t:\n    steps:\n      - uses: ${{ matrix.action }}\n"
        self.add_repo("dyn", files={".github/workflows/ci.yml": wf})
        r = self.run_script(repos=["dyn"])
        self.assertEqual(self.rows(r), [["dyn", "uses-pin", "unknown",
                                         ".github/workflows/ci.yml: ${{ matrix.action }}"]])

    def test_failed_file_fetch_is_unknown(self):
        self.add_repo("flaky")
        del self.routes["repos/acme/flaky/contents/.github/workflows/ci.yml?ref=main"]
        r = self.run_script(repos=["flaky"])
        self.assertEqual(self.rows(r), [["flaky", "uses", "unknown",
                                         "could not read .github/workflows/ci.yml"]])

    def test_action_yml_anywhere_is_scanned(self):
        self.add_repo("kit", files={".github/workflows/ci.yml": CLEAN_WF,
                                    "sub/action.yaml": "runs:\n  steps:\n    - uses: actions/cache@v4\n",
                                    "docs/notes.yml": "uses: actions/cache@v4\n"})
        r = self.run_script(repos=["kit"])
        self.assertEqual(self.rows(r), [["kit", "uses-pin", "drift", "sub/action.yaml: actions/cache@v4"]])

    def test_named_repo_must_be_public_source(self):
        self.add_repo("clean")
        r = self.run_script("hidden", repos=["clean"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.calls()[1:], [])

    def test_bad_policy_file_exits_2(self):
        self.policy.write_text(json.dumps({"default_workflow_permissions": "read"}))
        r = self.run_script(repos=["clean"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("bad policy file", r.stderr)

    def test_listing_failure_exits_2(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()
