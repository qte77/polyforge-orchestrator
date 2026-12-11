"""Mark open Dependabot alerts that the default branch has already fixed.

Dependabot closes an alert only when it next re-scans, so an alert can stay open after the
default branch's lockfile already resolves a patched version. estate-status.sh pipes each repo's
open alerts through this script, which tags every row `open` or `fixed-on-main`.

Usage: dependabot_fixed.py OWNER/REPO REF < rows

Input rows (tab-separated): label, "dependabot", severity, package, created, ecosystem,
manifest_path, vulnerable_version_range. Output rows: the first five columns plus the status, one
output row per input row, in order.

A row is `fixed-on-main` only when the manifest is a `uv.lock` (pip) or a `package-lock.json`
with a `packages` map (npm, lockfileVersion 2 or 3) that parses, the package is in it, every clause
of the range and every resolved version of the package parse, and none of those versions is in the
range. Anything else (other manifests, a failed fetch, a missing package, a pre-release that can't
be ordered) stays `open`, so a wrong answer can only keep an alert visible, never hide one.

The repo name is used only to fetch; it is never printed, since private repos appear in the
sweep under a label only.
"""
import json
import os
import re
import subprocess
import sys
import tomllib

OPS = {
    "<": lambda c: c < 0,
    "<=": lambda c: c <= 0,
    ">": lambda c: c > 0,
    ">=": lambda c: c >= 0,
    "=": lambda c: c == 0,
    "==": lambda c: c == 0,
}


def norm(name):
    """PEP 503 name normalisation."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_version(s):
    """(release tuple, suffix) for versions like 2.11.0 or 2.11.0rc1; None if not understood."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)([A-Za-z0-9.+\-]*)", s.strip())
    if not m:
        return None
    return tuple(int(x) for x in m.group(1).split(".")), m.group(2)


def compare(a, b):
    """-1, 0 or 1; None when only a suffix (pre-release, post-release, local) would decide it."""
    va, vb = parse_version(a), parse_version(b)
    if va is None or vb is None:
        return None
    n = max(len(va[0]), len(vb[0]))
    ra, rb = va[0] + (0,) * (n - len(va[0])), vb[0] + (0,) * (n - len(vb[0]))
    if ra != rb:
        return -1 if ra < rb else 1
    return 0 if va[1] == vb[1] else None


def in_range(version, vrange):
    """True or False when decidable, None otherwise. Ranges look like '>= 4.0.0, < 4.0.1'."""
    # Parse every clause before deciding, so an unknown clause keeps the row open wherever it sits.
    clauses = [re.fullmatch(r"(<=|>=|==|<|>|=)\s*(\S+)", p.strip()) for p in vrange.split(",")]
    if not vrange.strip() or not all(clauses):
        return None
    for m in clauses:
        c = compare(version, m.group(2))
        if c is None:
            return None
        if not OPS[m.group(1)](c):
            return False
    return True


LOCKFILES = {"uv.lock": "pip", "package-lock.json": "npm"}


def supported(ecosystem, manifest_path):
    return LOCKFILES.get(os.path.basename(manifest_path)) == ecosystem


def uv_versions(content, package):
    """Every version of the package in a uv.lock; None if the lock doesn't parse."""
    try:
        data = tomllib.loads(content)
    except (tomllib.TOMLDecodeError, TypeError):
        return None
    want = norm(package)
    return [str(p.get("version", "")) for p in data.get("package", [])
            if isinstance(p, dict) and norm(str(p.get("name", ""))) == want]


def npm_versions(content, package):
    """Every installed version of the package in a package-lock.json; None if the lock doesn't
    parse or has no `packages` map (lockfileVersion 1). Only node_modules entries count, so the
    root project and workspace folders don't. An aliased install sits under its alias folder with
    the real package name in `name`. npm names are compared exactly."""
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return None
    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, dict):
        return None
    return [str(p.get("version", "")) for path, p in packages.items()
            if "node_modules/" in path and isinstance(p, dict)
            and (p.get("name") or path.rsplit("node_modules/", 1)[1]) == package]


def classify(ecosystem, manifest_path, content, package, vrange):
    if not supported(ecosystem, manifest_path) or content is None:
        return "open"
    reader = uv_versions if ecosystem == "pip" else npm_versions
    versions = reader(content, package)
    if not versions:
        return "open"
    verdicts = [in_range(v, vrange) for v in versions]
    return "fixed-on-main" if all(v is False for v in verdicts) else "open"


def fetch(repo, ref, path):
    """Raw file content at ref, or None on any failure."""
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    try:
        p = subprocess.run(["gh", "api", f"repos/{repo}/contents/{path}?ref={ref}",
                            "-H", "Accept: application/vnd.github.raw"],
                           capture_output=True, text=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def main(argv):
    if len(argv) != 3:
        print("usage: dependabot_fixed.py OWNER/REPO REF < rows", file=sys.stderr)
        return 2
    repo, ref = argv[1], argv[2]
    rows = [ln.rstrip("\n").split("\t") for ln in sys.stdin if ln.strip()]
    if any(len(r) != 8 for r in rows):
        print("dependabot_fixed: expected 8 tab-separated columns per row", file=sys.stderr)
        return 1
    cache = {}
    for label, source, sev, pkg, created, eco, manifest, vrange in rows:
        if supported(eco, manifest) and manifest not in cache:
            cache[manifest] = fetch(repo, ref, manifest)
        status = classify(eco, manifest, cache.get(manifest), pkg, vrange)
        print("\t".join([label, source, sev, pkg, created, status]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
