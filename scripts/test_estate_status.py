"""Tests for how scripts/estate-status.sh uses dependabot_fixed.py, run offline in a temp dir.

Run from the repo root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

Each test copies estate-status.sh and the scripts it calls into a temp dir, swaps
dependabot_fixed.py for a stub, and puts stub `gh` and `claude` commands first on PATH. The stub
`gh` lists one private repo with two open Dependabot alerts and fails every other API call, the
way an unreachable endpoint would. Fixtures are synthetic (acme/*, gadget), not any real owner,
repo or package.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
COPIED = ("estate-status.sh", "colors.sh", "scrub-titles.py", "verify-redaction.py", "redact_names.py")

GH = r"""#!/bin/sh
case "$1 $2" in
  "repo list")
    case " $* " in
      *" --source "*) printf 'acme-private\ttrue\tmain\n' ;;
      *) printf 'acme-private\n' ;;
    esac ;;
  "pr list"|"issue list") ;;
  "api notifications") ;;
  "api repos/acme/acme-private/dependabot/alerts?state=open&per_page=100")
    printf 'private-01\tdependabot\tcritical\tgadget\t2026-11-01\tpip\tuv.lock\t< 2.0.0\n'
    printf 'private-01\tdependabot\thigh\tgizmo\t2026-11-02\tnpm\tpackage-lock.json\t< 1.0.0\n' ;;
  *) exit 1 ;;
esac
"""

HELPER_FAILS = "import sys\nsys.stdin.read()\nsys.exit(1)\n"
HELPER_DROPS_A_ROW = ("import sys\nrows = [l.rstrip('\\n').split('\\t') for l in sys.stdin if l.strip()]\n"
                      "print('\\t'.join(rows[0][:5] + ['fixed-on-main']))\n")
HELPER_ALL_FIXED = ("import sys\nfor l in sys.stdin:\n    if l.strip():\n"
                    "        print('\\t'.join(l.split('\\t')[:5] + ['fixed-on-main']))\n")


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs bash and jq")
class FixedOnMainFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.scripts = self.tmp / "forge" / "scripts"
        self.scripts.mkdir(parents=True)
        for name in COPIED:
            shutil.copy(ROOT / "scripts" / name, self.scripts)
        stubs = self.tmp / "bin"
        stubs.mkdir()
        for name, body in (("gh", GH), ("claude", "#!/bin/sh\necho '[]'\n")):
            (stubs / name).write_text(body)
            (stubs / name).chmod(0o755)
        self.env = {**os.environ, "HOME": str(self.tmp), "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"}

    def run_sweep(self, helper):
        (self.scripts / "dependabot_fixed.py").write_text(helper)
        r = subprocess.run(["bash", str(self.scripts / "estate-status.sh"), "--owner", "acme", "--scope", "private",
                            "--out", str(self.tmp / "runs")], env=self.env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = Path(r.stdout.splitlines()[-1])
        alerts = [ln.split("\t") for ln in (out / "alerts.tsv").read_text().splitlines()[1:]]
        repo = (out / "repos.tsv").read_text().splitlines()[1].split("\t")
        return r.stdout, alerts, repo

    def assert_all_counted_open(self, stdout, alerts, repo):
        self.assertIn("private-01: fixed-on-main check failed, counting its Dependabot alerts as open", stdout)
        self.assertEqual([(a[3], a[5]) for a in alerts], [("gadget", "open"), ("gizmo", "open")])
        self.assertEqual((repo[5], repo[6], repo[15]), ("1", "1", "0"))  # dep_crit, dep_high, dep_fixed_on_main

    def test_failing_helper_counts_every_alert_open(self):
        self.assert_all_counted_open(*self.run_sweep(HELPER_FAILS))

    def test_helper_with_the_wrong_row_count_counts_every_alert_open(self):
        self.assert_all_counted_open(*self.run_sweep(HELPER_DROPS_A_ROW))

    def test_working_helper_moves_alerts_out_of_the_counts(self):
        stdout, alerts, repo = self.run_sweep(HELPER_ALL_FIXED)
        self.assertNotIn("fixed-on-main check failed", stdout)
        self.assertEqual([a[5] for a in alerts], ["fixed-on-main", "fixed-on-main"])
        self.assertEqual((repo[5], repo[6], repo[15]), ("0", "0", "2"))


if __name__ == "__main__":
    unittest.main()
