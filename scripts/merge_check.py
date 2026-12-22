"""Dry-run merge gate: per PR, say "ready" for the owner's merge or "owner" with the reasons.

Read-only: every call is `gh api --method GET` or `gh pr view`; nothing is merged, approved,
commented on or written.

Checks, per PR:
- head, state: the head SHA is the reviewed SHA given on the command line; the PR is open, not draft.
- fork, author: the head is in the base repository, not a fork. The PR author is listed.
- required-check: every context that rules/branches/<base> requires reported green on that SHA.
  A rule that names an app is met by that app's check runs only; without one, a commit status counts
  too. success, neutral and skipped count as green. absent, pending and failed are kept apart. A
  pending row shows its age; past PENDING_LIMIT_HOURS, or with no readable time, it names the owner
  action. No required status checks rule is not-checked.
- other-check, workflow-runs: a check run or status that no required check counted is failed or
  pending, or a workflow run on the SHA has zero jobs.
- base, behind, mergeable: the base is the default branch, the SHA is not behind it (compare API),
  and GitHub reports it mergeable and clean.
- protected-paths: no changed file (old or new name) matches PROTECTED_PATTERNS in cc-parallel.sh.
- bypass: each ruleset of the base branch lists no bypass actors. GitHub returns that list only to a
  token with write access to the ruleset; without it the row is not-checked.
- extra-approval: whether require_extra_approval_for_unattributed_changes may apply (it is on, at
  least one approval is required, and the author or a commit author is not a known user).
- closes: issues the merge would close. Listed for a human; only a negated keyword ("does not
  close #N", which still closes) sends the PR to the owner.
- recheck: the head SHA, base branch, base SHA and the base tip that compare reports did not move
  while the gate ran.

Usage: merge_check.py [--retry-delay SECONDS] OWNER/REPO PR SHA [OWNER/REPO PR SHA ...]
SHA is the full 40-character hex SHA that was reviewed; pin the merge to it
(gh pr merge --match-head-commit).

Output (stdout, tab-separated): a header, then rows of repo, pr, check, status, detail, ending per
PR with a verdict row. Every status other than ok and info is a reason for "owner". A failed or
unreadable call is not-checked. Classic branch protection is not read.
Exit: 0 all ready, 1 any owner, 2 usage error.
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

PATTERN_SOURCE = Path(__file__).resolve().parent / "cc-parallel.sh"
SHA_RE = re.compile(r"[0-9a-fA-F]{40}")
REPO_RE = re.compile(r"(?!\.\.?/)[A-Za-z0-9_.-]+/(?!\.\.?$)[A-Za-z0-9_.-]+")
GREEN = ("success", "neutral", "skipped")
CLEAN_STATES = ("clean", "has_hooks")
EXTRA_APPROVAL = "require_extra_approval_for_unattributed_changes"
MERGEABLE_RETRIES = 3
MAX_PAGES = 40
PENDING_LIMIT_HOURS = 6
CLOCK_SKEW_SECONDS = 300
OWNER_ACTION = "owner: enable the app or re-run from the check's own service"
CLOSING_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\b:?\s+"
    r"((?:[\w.-]+/[\w.-]+)?#\d+|https://github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+)", re.IGNORECASE)
NEGATION_RE = re.compile(r"(?:\b(?:not|cannot|never|no)\b|n['’]t\b)(?:\W+\w+){0,3}\W*$", re.IGNORECASE)


class Unreadable(Exception):
    """A fact could not be read; the message says which."""


def gh(args):
    """stdout of a gh call, or None if it failed. Token variables are dropped as in estate-status.sh."""
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    try:
        p = subprocess.run(["gh", *args], capture_output=True, text=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        return None
    return p.stdout if p.returncode == 0 else None


def read_json(args, what, kind):
    out = gh(args)
    try:
        data = json.loads(out) if out is not None else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, kind):
        raise Unreadable(f"could not read {what}")
    return data


def get(path, kind=dict):
    """A GET request; the method is always given, so no flag can turn it into a write."""
    return read_json(["api", "--method", "GET", path], path.split("?")[0], kind)


def pages(path, key=None):
    """All items of a paged list. With `key`, the response wraps the list and gives total_count."""
    items = []
    joiner = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 1):
        data = get(f"{path}{joiner}per_page=100&page={page}", dict if key else list)
        batch = data[key] if key else data
        items += batch
        if len(batch) < 100:
            if key and len(items) != data["total_count"]:
                raise Unreadable(f"read {len(items)} of {data['total_count']} from {path.split('?')[0]}")
            return items
    raise Unreadable(f"too many pages in {path.split('?')[0]}")


def protected_patterns():
    """The PROTECTED_PATTERNS array of cc-parallel.sh, the one list of protected paths."""
    try:
        text = PATTERN_SOURCE.read_text()
    except (OSError, UnicodeDecodeError):
        raise Unreadable(f"could not read {PATTERN_SOURCE.name}") from None
    block = re.search(r"^PROTECTED_PATTERNS=\($(.*?)^\)$", text, re.MULTILINE | re.DOTALL)
    patterns = []
    for line in (block.group(1) if block else "").splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        entry = re.fullmatch(r"\s*'([^']+)'\s*(?:#.*)?", line)
        if not entry:
            raise Unreadable(f"PROTECTED_PATTERNS in {PATTERN_SOURCE.name} has a line this cannot parse")
        patterns.append(entry.group(1))
    if not patterns:
        raise Unreadable(f"no PROTECTED_PATTERNS found in {PATTERN_SOURCE.name}")
    return patterns


def clean(value):
    """One line, no tabs or control, format or separator characters: the text is untrusted."""
    return "".join(" " if unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" else c
                   for c in str(value))


def check_state(entry):
    """(ok, pending or failed; GitHub's word) for a check run or a commit status."""
    if "state" in entry:
        return {"success": "ok", "pending": "pending"}.get(entry["state"], "failed"), entry["state"]
    if entry["status"] != "completed":
        return "pending", entry["status"]
    return ("ok" if entry["conclusion"] in GREEN else "failed"), entry["conclusion"]


def worst(states):
    """The status that decides for several reports under one name, and their words."""
    order = ("failed", "pending", "ok")
    return min((s for s, _ in states), key=order.index), ", ".join(sorted({str(w) for _, w in states}))


def pending_age(entries):
    """What to add to a pending row: the age of the oldest pending report, and what to do when it is old."""
    now, ages = datetime.now(timezone.utc), []
    for entry in entries:
        stamp = entry.get("started_at") or entry.get("created_at")
        try:
            seconds = (now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds()
        except (AttributeError, TypeError, ValueError):
            seconds = None
        if seconds is None or seconds < -CLOCK_SKEW_SECONDS:
            return f"age unknown; {OWNER_ACTION}"
        ages.append(max(seconds, 0))
    hours, minutes = divmod(int(max(ages)) // 60, 60)
    old = f", over {PENDING_LIMIT_HOURS}h; {OWNER_ACTION}" if max(ages) > PENDING_LIMIT_HOURS * 3600 else ""
    return f"pending for {hours}h {minutes}m{old}"


class Gate:
    """One PR. Each check appends rows; the verdict is ready only if no row is a reason."""

    def __init__(self, repo, number, sha, delay):
        self.repo, self.number, self.sha, self.delay = repo, number, sha.lower(), delay
        self.api = f"repos/{repo}"
        self.found = []
        self.pr = self.base = None
        self.tip = None

    def row(self, check, status, detail):
        self.found.append((check, status, detail))

    def attempt(self, check, func):
        """Run one check; anything unreadable or unexpected is a not-checked row, never a pass."""
        try:
            return func()
        except Unreadable as e:
            self.row(check, "not-checked", str(e))
        except Exception as e:  # Reason: a response of an unexpected shape must not end the run.
            self.row(check, "not-checked", f"unexpected response ({type(e).__name__}: {e})")
        return None

    def read_pr(self):
        pr = get(f"{self.api}/pulls/{self.number}")
        pr["head"]["sha"], pr["base"]["ref"]  # Reason: fail here if the shape is wrong.
        return pr

    def settled_pr(self):
        """The PR, read again while GitHub has not yet computed whether it is mergeable."""
        pr = self.read_pr()
        for _ in range(MERGEABLE_RETRIES):
            if pr.get("mergeable") is not None and pr.get("mergeable_state") != "unknown":
                break
            time.sleep(self.delay)
            pr = self.read_pr()
        return pr

    def run(self):
        self.pr = self.attempt("pr", self.settled_pr)
        if self.pr is None:
            return self.found
        self.base = self.pr["base"]["ref"]
        self.attempt("head", self.head)
        self.attempt("fork", self.fork)
        self.attempt("author", self.author)
        self.attempt("state", self.state)
        rules = self.attempt("required-check", lambda: pages(
            f"{self.api}/rules/branches/{urllib.parse.quote(self.base, safe='')}"))
        commits = self.attempt("closing-issues", self.read_commits)
        if rules is not None:
            self.attempt("required-check", lambda: self.checks(rules))
            self.attempt("bypass", lambda: self.bypass(rules))
            self.attempt("extra-approval", lambda: self.extra_approval(rules, commits))
        self.attempt("workflow-runs", self.workflow_runs)
        self.attempt("base", self.base_branch)
        self.attempt("behind", self.behind)
        self.attempt("mergeable", self.mergeable)
        self.attempt("protected-paths", self.protected_paths)
        self.attempt("closes", lambda: self.closes(commits or []))
        self.attempt("recheck", self.recheck)
        return self.found

    def head(self):
        head = self.pr["head"]["sha"].lower()
        if head == self.sha:
            self.row("head", "ok", head)
        else:
            self.row("head", "failed", f"head is {head}, reviewed {self.sha}; review the new head")

    def fork(self):
        repo = self.pr["head"]["repo"]
        head = repo.get("full_name") if repo else None
        base = self.pr["base"]["repo"]["full_name"]
        if not head:
            self.row("fork", "failed", "head repository is gone or unreadable")
        elif head != base:
            self.row("fork", "failed", f"head is in {head}, a fork of {base}")
        else:
            self.row("fork", "ok", f"head is in {base}")

    def author(self):
        login = self.pr["user"]["login"]
        if not isinstance(login, str) or not login:
            raise Unreadable("the PR has no author login")
        self.row("author", "info", login)

    def state(self):
        if self.pr["state"] != "open":
            self.row("state", "failed", f"PR is {self.pr['state']}")
        elif self.pr["draft"] is not False:
            self.row("state", "failed", "PR is a draft")
        else:
            self.row("state", "ok", "open, not draft")

    def checks(self, rules):
        required = {(c["context"], c.get("integration_id"))
                    for r in rules if r["type"] == "required_status_checks"
                    for c in r["parameters"]["required_status_checks"]}
        runs = pages(f"{self.api}/commits/{self.sha}/check-runs", "check_runs")
        statuses = pages(f"{self.api}/commits/{self.sha}/status", "statuses")
        if not required:
            self.row("required-check", "not-checked",
                     f"no required status checks rule for {self.base}; classic branch protection is not read")
        counted = []
        for context, app in sorted(required, key=str):
            named = [r for r in runs if r["name"] == context]
            posted = [s for s in statuses if s["context"] == context]
            # A rule that names an app is met by that app's check runs only: a status carries no app.
            mine = [r for r in named if app is None or r["app"]["id"] == app]
            mine += posted if app is None else []
            counted += mine
            notes = []
            if app is not None and any(r["app"]["id"] != app for r in named):
                notes.append("a check run of that name is from another app")
            if app is not None and posted:
                notes.append("a commit status of that name does not count, the rule names an app")
            note = f" ({'; '.join(notes)})" if notes else ""
            if mine:
                status, words = worst([check_state(e) for e in mine])
                waiting = [e for e in mine if check_state(e)[0] == "pending"]
                age = f"; {pending_age(waiting)}" if waiting else ""
                self.row("required-check", status, f"{context}: {words}{note}{age}")
            else:
                self.row("required-check", "absent", f"{context}: never reported on {self.sha}{note}; "
                         f"{OWNER_ACTION}")
        names = {context for context, _ in required}
        for entry in runs + statuses:
            if any(entry is used for used in counted):
                continue
            name = entry["name"] if "name" in entry else entry["context"]
            status, word = check_state(entry)
            if status != "ok":
                why = "does not count for the required check" if name in names else "not required"
                self.row("other-check", status, f"{name} ({why}): {word}")

    def bypass(self, rules):
        ids = sorted({r["ruleset_id"] for r in rules})
        if not ids:
            self.row("bypass", "not-checked", f"no ruleset applies to {self.base}")
        for ruleset in ids:
            self.attempt("bypass", lambda: self.one_ruleset(ruleset))

    def one_ruleset(self, ruleset):
        detail = get(f"{self.api}/rulesets/{int(ruleset)}")
        if detail["id"] != ruleset:
            raise Unreadable(f"ruleset {ruleset}: the response is for another ruleset")
        actors, mine = detail.get("bypass_actors"), detail.get("current_user_can_bypass")
        if mine is not None and mine != "never":
            self.row("bypass", "bypass", f"ruleset {ruleset}: this token can bypass ({mine})")
        if not isinstance(actors, list):
            self.row("bypass", "not-checked", f"ruleset {ruleset}: bypass_actors not returned; "
                     "it needs write access to the ruleset")
        elif actors:
            who = ", ".join(f"{a.get('actor_type')} {a.get('actor_id')} ({a.get('bypass_mode')})"
                            for a in actors)
            self.row("bypass", "bypass", f"ruleset {ruleset}: {who}")
        else:
            self.row("bypass", "ok", f"ruleset {ruleset}: no bypass actors")

    def extra_approval(self, rules, commits):
        pulls = [r["parameters"] for r in rules if r["type"] == "pull_request"]
        if not rules:
            self.row("extra-approval", "not-checked", f"no ruleset applies to {self.base}")
        elif not pulls:
            self.row("extra-approval", "ok", "no pull_request rule")
        for params in pulls:
            on, approvals = params.get(EXTRA_APPROVAL), params.get("required_approving_review_count")
            if not isinstance(on, bool) or not isinstance(approvals, int):
                self.row("extra-approval", "not-checked",
                         f"the pull_request rule lacks {EXTRA_APPROVAL} or the approval count")
            elif not on:
                self.row("extra-approval", "ok", "off")
            elif approvals == 0:
                self.row("extra-approval", "ok", "on, no effect: the rule requires 0 approvals")
            elif commits is None:
                self.row("extra-approval", "not-checked", "commit authors unknown")
            else:
                author = self.pr["user"]["type"]
                unlinked = sum((c["author"] or {}).get("type") != "User" for c in commits)
                detail = (f"on, {approvals} approvals required; PR author type {author}, "
                          f"{unlinked} of {len(commits)} commits without a user author")
                self.row("extra-approval", "ok" if author == "User" and not unlinked else "may-apply", detail)

    def workflow_runs(self):
        runs = pages(f"{self.api}/actions/runs?head_sha={self.sha}", "workflow_runs")
        empty = 0
        for run in runs:
            if get(f"{self.api}/actions/runs/{int(run['id'])}/jobs?per_page=1")["total_count"] == 0:
                empty += 1
                status = "failed" if run["status"] == "completed" else "pending"
                self.row("workflow-runs", status, f"{run.get('name')} (run {run['id']}) has zero jobs")
        if not empty:
            self.row("workflow-runs", "ok", f"{len(runs)} runs, none without jobs")

    def base_branch(self):
        default = self.pr["base"]["repo"]["default_branch"]
        if self.base == default:
            self.row("base", "ok", self.base)
        else:
            self.row("base", "failed", f"base is {self.base}, not the default branch {default}")

    def compare(self):
        return get(f"{self.api}/compare/{urllib.parse.quote(self.base)}...{self.sha}?per_page=1")

    def behind(self):
        compare = self.compare()
        behind = compare["behind_by"]
        self.tip = compare.get("base_commit", {}).get("sha")
        if not isinstance(behind, int):
            raise Unreadable("compare gave no behind_by")
        if behind:
            self.row("behind", "failed", f"{behind} commits behind {self.base}; update the branch")
        else:
            self.row("behind", "ok", f"not behind {self.base}")

    def mergeable(self):
        mergeable, state = self.pr["mergeable"], self.pr["mergeable_state"]
        if mergeable is None or state == "unknown":
            self.row("mergeable", "not-checked", f"UNKNOWN after {MERGEABLE_RETRIES} retries")
        elif mergeable is True and state in CLEAN_STATES:
            self.row("mergeable", "ok", state)
        else:
            self.row("mergeable", "failed", f"mergeable {mergeable}, state {state}")

    def protected_paths(self):
        patterns = [p.lower() for p in protected_patterns()]
        files = pages(f"{self.api}/pulls/{self.number}/files")
        hits = 0
        for entry in files:
            for path in filter(None, (entry["filename"], entry.get("previous_filename"))):
                if any(fnmatch.fnmatchcase(f"/{path}".lower(), p) for p in patterns):
                    hits += 1
                    self.row("protected-paths", "protected", path)
        total = self.pr["changed_files"]
        if len(files) != total:
            self.row("protected-paths", "not-checked", f"the files API listed {len(files)} of {total}")
        elif not hits:
            self.row("protected-paths", "ok", f"{total} files, none protected")

    def read_commits(self):
        commits = pages(f"{self.api}/pulls/{self.number}/commits")
        if len(commits) != self.pr["commits"]:
            raise Unreadable(f"the commits API listed {len(commits)} of {self.pr['commits']}")
        return commits

    def closes(self, commits):
        """With no readable commits the title and body are still listed."""
        view = read_json(["pr", "view", str(self.number), "-R", self.repo, "--json", "closingIssuesReferences"],
                         "closingIssuesReferences", dict)
        linked = [i["url"] for i in view["closingIssuesReferences"]]
        for url in linked:
            self.row("closes", "info", f"{url} (linked by GitHub)")
        texts = [("title", self.pr["title"]), ("body", self.pr["body"] or "")]
        texts += [("commit message", c["commit"]["message"]) for c in commits]
        seen = set()
        for where, text in texts:
            for line in text.splitlines():
                for hit in CLOSING_RE.finditer(line):
                    negated = NEGATION_RE.search(line[:hit.start()])
                    status = "negated" if negated else "info"
                    note = "negated, but the keyword still closes it" if negated else "keyword"
                    if (status, where, hit.group(1)) not in seen:
                        seen.add((status, where, hit.group(1)))
                        self.row("closes", status, f"{hit.group(1)} ({note} in the {where})")
        if not linked and not seen:
            self.row("closes", "ok", "no issues")

    def recheck(self):
        now = self.read_pr()
        # base.sha in the PR object can lag the branch, so the branch tip that compare reports is read too.
        tip = self.compare()["base_commit"]["sha"]
        if self.tip is None:
            raise Unreadable("the first compare gave no base tip")
        seen = [(pr["head"]["sha"], pr["base"]["ref"], pr["base"]["sha"]) for pr in (self.pr, now)]
        if seen[0] != seen[1] or tip != self.tip:
            self.row("recheck", "failed", "head or base moved while checking; run again")
        else:
            self.row("recheck", "ok", "head, base branch, base SHA and base tip unchanged")


def parse(argv):
    ap = argparse.ArgumentParser(description="Dry-run merge gate (read-only).")
    ap.add_argument("--retry-delay", type=float, default=2.0,
                    help="seconds between reads while mergeable is unknown")
    ap.add_argument("triples", nargs="+", metavar="OWNER/REPO PR SHA")
    args = ap.parse_args(argv)
    if len(args.triples) % 3:
        ap.error("arguments come in threes: OWNER/REPO PR SHA")
    triples = list(zip(*[iter(args.triples)] * 3))
    for repo, number, sha in triples:
        if not REPO_RE.fullmatch(repo):
            ap.error(f"not OWNER/REPO: {repo!r}")
        if not re.fullmatch(r"[1-9][0-9]*", number):
            ap.error(f"not a PR number: {number!r}")
        if not SHA_RE.fullmatch(sha):
            ap.error(f"not a full 40-character hex SHA: {sha!r}")
    return triples, args.retry_delay


def main(argv):
    triples, delay = parse(argv[1:])
    print("repo\tpr\tcheck\tstatus\tdetail")
    code = 0
    for repo, number, sha in triples:
        gate = Gate(repo, int(number), sha, delay)
        try:
            found = gate.run()
        except Exception as e:  # Reason: whatever breaks, the verdict is "owner".
            found = gate.found + [("pr", "not-checked", f"gate error ({type(e).__name__}: {e})")]
        reasons = sorted({f"{check} {status}" for check, status, _ in found if status not in ("ok", "info")})
        if reasons:
            code = 1
            found.append(("verdict", "owner", "; ".join(reasons)))
        else:
            found.append(("verdict", "ready", f"ready for the owner's merge; pin the merge to {gate.sha}"))
        for row in found:
            print("\t".join(clean(v) for v in (repo, number, *row)))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
