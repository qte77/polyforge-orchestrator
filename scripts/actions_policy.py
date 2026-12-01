"""Report where an owner's public repos differ from the Actions policy in config/actions-policy.json.

Read-only: every call is `gh repo list` or `gh api --method GET`, and nothing is ever changed.
Private repos are never scanned: the repo set is the owner's public, non-archived source repos.

Per repo it reports three checks:
- uses-pin: a `uses:` ref in a workflow or action.yml that isn't pinned to a full commit SHA
  (a docker:// ref to a sha256 digest). A ref built from an expression is `unknown`.
- token: default_workflow_permissions differs from the policy (`read`).
- required-checks: a check context the policy lists is not required on the default branch. The
  effective rules come from rules/branches/<default branch>, which merges repo and org rulesets.
  No required_status_checks rule is drift; no rule at all is `not-checked`, since classic branch
  protection is not read.

Usage: actions_policy.py [--owner NAME] [--policy FILE] [REPO ...]
REPO limits the scan to those names; each must be one of the owner's public source repos.

Output (stdout, tab-separated): a header, then one row per finding: repo, check, status, detail.
status is drift, not-checked or unknown (a call failed; never read as clean). A summary goes to
stderr. Exit: 0 no findings, 1 findings, 2 usage error or the repo listing failed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

POLICY_KEYS = ("default_workflow_permissions", "required_checks")
DEFAULT_POLICY = Path(__file__).resolve().parent.parent / "config" / "actions-policy.json"
# Reason: an expression ref like ${{ matrix.action }} has spaces, so it is captured whole.
USES_RE = re.compile(r"""^\s*(?:-\s+)?uses:\s*['"]?([^\s'"#]*\$\{\{.*?\}\}[^\s'"#]*|[^\s'"#]+)""")
SHA_RE = re.compile(r"[0-9a-fA-F]{40}")
DIGEST_RE = re.compile(r"@sha256:[0-9a-fA-F]{64}$")
WORKFLOW_RE = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
ACTION_RE = re.compile(r"(^|/)action\.ya?ml$")


def parse_uses(text):
    """Every `uses:` value in a workflow or action file, in order. Commented lines are skipped."""
    return [m.group(1) for line in text.splitlines() if (m := USES_RE.match(line))]


def ref_kind(ref):
    if ref.startswith("./"):
        return "local"
    if ref.startswith("docker://"):
        return "docker"
    if "${{" in ref:
        return "expression"
    return "remote"


def is_pinned(ref):
    if ref_kind(ref) == "docker":
        return bool(DIGEST_RE.search(ref))
    _, _, version = ref.rpartition("@")
    return "@" in ref and bool(SHA_RE.fullmatch(version))


def required_check_findings(rules, wanted):
    """(status, detail) for each policy check the default branch's effective rules don't require."""
    if not rules:
        return [("not-checked",
                 "no ruleset applies to the default branch; classic branch protection is not read")]
    status_rules = [r for r in rules if r.get("type") == "required_status_checks"]
    if not status_rules:
        return [("drift", "no required status checks rule")]
    have = {c.get("context") for r in status_rules
            for c in (r.get("parameters") or {}).get("required_status_checks") or []}
    return [("drift", f"{c} is not a required check") for c in wanted if c not in have]


def show(value):
    return json.dumps(value) if isinstance(value, bool) or value is None else str(value)


def gh(args):
    """stdout of a gh call, or None if it failed. Token variables are dropped as in estate-status.sh."""
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    try:
        p = subprocess.run(["gh", *args], capture_output=True, text=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def get(path, raw=False):
    """A GET request; the method is always given, so no flag can turn it into a write."""
    args = ["api", "--method", "GET", path]
    if raw:
        args += ["-H", "Accept: application/vnd.github.raw"]
    return gh(args)


def get_json(path):
    out = get(path)
    try:
        return json.loads(out) if out is not None else None
    except json.JSONDecodeError:
        return None


def load_policy(path):
    data = json.loads(Path(path).read_text())
    keys = {k for k in data if not k.startswith("_")}
    if keys != set(POLICY_KEYS):
        raise ValueError(f"policy keys must be exactly {', '.join(POLICY_KEYS)}")
    checks = data["required_checks"]
    if not isinstance(checks, list) or not all(isinstance(c, str) and c for c in checks):
        raise ValueError("required_checks must be a list of check names")
    return data


def scan(owner, name, branch, policy):
    """Findings for one repo as (check, status, detail) tuples."""
    base = f"repos/{owner}/{name}"
    ref = urllib.parse.quote(branch, safe="")
    found = []

    def unknown(check, what):
        found.append((check, "unknown", f"could not read {what}"))

    workflow = get_json(f"{base}/actions/permissions/workflow")
    if workflow is None:
        unknown("token", "actions/permissions/workflow")
    elif (live := workflow.get("default_workflow_permissions")) != policy["default_workflow_permissions"]:
        found.append(("token", "drift", f"default_workflow_permissions is {show(live)}; policy: "
                                        f"{show(policy['default_workflow_permissions'])}"))

    rules = get_json(f"{base}/rules/branches/{ref}")
    if not isinstance(rules, list):
        unknown("required-checks", f"rules/branches/{branch}")
    else:
        found += [("required-checks", status, detail)
                  for status, detail in required_check_findings(rules, policy["required_checks"])]

    tree = get_json(f"{base}/git/trees/{ref}?recursive=1")
    if tree is None or tree.get("truncated"):
        unknown("uses", "the file tree" if tree is None else "the whole file tree (truncated)")
        return found
    paths = sorted(e["path"] for e in tree.get("tree", []) if e.get("type") == "blob"
                   and (WORKFLOW_RE.match(e["path"]) or ACTION_RE.search(e["path"])))
    for path in paths:
        text = get(f"{base}/contents/{urllib.parse.quote(path)}?ref={ref}", raw=True)
        if text is None:
            unknown("uses", path)
            continue
        for uses in parse_uses(text):
            kind = ref_kind(uses)
            if kind == "expression":
                found.append(("uses-pin", "unknown", f"{path}: {uses}"))
            elif kind != "local" and not is_pinned(uses):
                found.append(("uses-pin", "drift", f"{path}: {uses}"))
    return found


def list_public(owner):
    out = gh(["repo", "list", owner, "--visibility", "public", "--no-archived", "--source",
              "--limit", "400", "--json", "name,defaultBranchRef"])
    if out is None:
        return None
    try:
        return {r["name"]: (r.get("defaultBranchRef") or {}).get("name") or "main" for r in json.loads(out)}
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def main(argv):
    ap = argparse.ArgumentParser(description="Report Actions policy drift (read-only).")
    ap.add_argument("--owner", default="qte77")
    ap.add_argument("--policy", default=str(DEFAULT_POLICY))
    ap.add_argument("repos", nargs="*")
    args = ap.parse_args(argv[1:])
    try:
        policy = load_policy(args.policy)
    except (OSError, ValueError) as e:
        print(f"actions_policy: bad policy file: {e}", file=sys.stderr)
        return 2
    repos = list_public(args.owner)
    if not repos:
        print(f"actions_policy: listing public repos of '{args.owner}' failed or found none",
              file=sys.stderr)
        return 2
    names = args.repos or sorted(repos, key=str.lower)
    missing = [n for n in names if n not in repos]
    if missing:
        print(f"actions_policy: not a public source repo of {args.owner}: {', '.join(missing)}",
              file=sys.stderr)
        return 2
    print("repo\tcheck\tstatus\tdetail")
    counts = {"drift": 0, "not-checked": 0, "unknown": 0}
    for name in names:
        for check, status, detail in scan(args.owner, name, repos[name], policy):
            counts[status] += 1
            print(f"{name}\t{check}\t{status}\t{detail}")
    if counts["unknown"]:
        print(f"actions_policy: warning: {counts['unknown']} check(s) could not be read; see the"
              " unknown rows", file=sys.stderr)
    print(f"actions_policy: {len(names)} repos, {counts['drift']} drift,"
          f" {counts['not-checked']} not-checked, {counts['unknown']} unknown", file=sys.stderr)
    return 1 if any(counts.values()) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
