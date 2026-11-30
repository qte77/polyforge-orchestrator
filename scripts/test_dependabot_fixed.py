"""Unit tests for dependabot_fixed, the fixed-on-main check estate-status.sh runs on each repo's
open Dependabot alerts.

Run from the worktree root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

Fixtures are synthetic (widget, acme/*), not any real owner, repo or package.
"""
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import dependabot_fixed as df  # noqa: E402


def uv_lock(*pkgs):
    """A minimal uv.lock with one [[package]] table per (name, version)."""
    parts = ['version = 1\nrequires-python = ">=3.12"\n']
    for name, ver in pkgs:
        parts.append(f'\n[[package]]\nname = "{name}"\nversion = "{ver}"\nsource = {{ registry = "https://pypi.org/simple" }}\n')
    return "".join(parts)


def classify(content, package, vrange, manifest="uv.lock", ecosystem="pip"):
    return df.classify(ecosystem, manifest, content, package, vrange)


class ClassifyTest(unittest.TestCase):
    def test_resolved_inside_range_is_open(self):
        self.assertEqual(classify(uv_lock(("widget", "2.10.0")), "widget", "< 2.11.0"), "open")

    def test_resolved_at_first_patched_is_fixed(self):
        self.assertEqual(classify(uv_lock(("widget", "2.11.0")), "widget", "< 2.11.0"), "fixed-on-main")

    def test_any_vulnerable_copy_keeps_it_open(self):
        lock = uv_lock(("widget", "2.10.0"), ("widget", "2.16.2"))
        self.assertEqual(classify(lock, "widget", "< 2.12.0"), "open")

    def test_all_copies_patched_is_fixed(self):
        lock = uv_lock(("widget", "2.12.0"), ("widget", "2.16.2"))
        self.assertEqual(classify(lock, "widget", "< 2.12.0"), "fixed-on-main")

    def test_inclusive_upper_bound(self):
        self.assertEqual(classify(uv_lock(("widget", "11.1")), "widget", "<= 11.1"), "open")
        self.assertEqual(classify(uv_lock(("widget", "11.2")), "widget", "<= 11.1"), "fixed-on-main")

    def test_comma_joined_range(self):
        rng = ">= 4.0.0, < 4.0.1"
        self.assertEqual(classify(uv_lock(("widget", "3.9")), "widget", rng), "fixed-on-main")
        self.assertEqual(classify(uv_lock(("widget", "4.0.0")), "widget", rng), "open")
        self.assertEqual(classify(uv_lock(("widget", "4.0.1")), "widget", rng), "fixed-on-main")

    def test_exact_version_range(self):
        self.assertEqual(classify(uv_lock(("widget", "0.2.0")), "widget", "= 0.2.0"), "open")
        self.assertEqual(classify(uv_lock(("widget", "0.2.1")), "widget", "= 0.2.0"), "fixed-on-main")

    def test_package_names_are_normalised(self):
        lock = uv_lock(("Widget_Core", "2.0.0"))
        self.assertEqual(classify(lock, "widget-core", "< 2.0.0"), "fixed-on-main")
        self.assertEqual(classify(lock, "widget.core", "< 3.0.0"), "open")

    def test_package_missing_from_lock_stays_open(self):
        self.assertEqual(classify(uv_lock(("other", "9.9.9")), "widget", "< 1.0.0"), "open")

    def test_undecidable_prerelease_stays_open(self):
        self.assertEqual(classify(uv_lock(("widget", "2.11.0rc1")), "widget", "< 2.11.0"), "open")

    def test_prerelease_of_a_later_release_is_ordered(self):
        self.assertEqual(classify(uv_lock(("widget", "3.0.0rc1")), "widget", "< 2.11.0"), "fixed-on-main")

    def test_unparseable_range_stays_open(self):
        self.assertEqual(classify(uv_lock(("widget", "2.0.0")), "widget", "~> 1.0"), "open")
        self.assertEqual(classify(uv_lock(("widget", "2.0.0")), "widget", ""), "open")

    def test_unsupported_manifest_stays_open(self):
        lock = uv_lock(("widget", "9.0.0"))
        self.assertEqual(classify(lock, "widget", "< 1.0.0", manifest="pyproject.toml"), "open")
        self.assertEqual(classify(lock, "widget", "< 1.0.0", manifest="sub/package-lock.json", ecosystem="npm"), "open")

    def test_uv_lock_in_a_subdirectory(self):
        self.assertEqual(classify(uv_lock(("widget", "2.0.0")), "widget", "< 1.0.0", manifest="app/uv.lock"),
                         "fixed-on-main")

    def test_broken_or_missing_lock_stays_open(self):
        self.assertEqual(classify("[[package]\nname =", "widget", "< 1.0.0"), "open")
        self.assertEqual(classify(None, "widget", "< 1.0.0"), "open")


ROW = "private-03\tdependabot\thigh\twidget\t2026-11-01\tpip\tuv.lock\t< 2.0.0"


class MainTest(unittest.TestCase):
    def run_main(self, stdin, fetch):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(df, "fetch", fetch), mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = df.main(["dependabot_fixed.py", "acme/secret-widget-repo", "main"])
        return rc, out.getvalue(), err.getvalue()

    def test_rows_keep_label_and_gain_status(self):
        two = ROW + "\n" + ROW.replace("widget", "gadget") + "\n"
        rc, out, _ = self.run_main(two, lambda repo, ref, path: uv_lock(("widget", "2.1.0"), ("gadget", "1.0.0")))
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), [
            "private-03\tdependabot\thigh\twidget\t2026-11-01\tfixed-on-main",
            "private-03\tdependabot\thigh\tgadget\t2026-11-01\topen",
        ])

    def test_each_manifest_fetched_once(self):
        calls = []

        def fetch(repo, ref, path):
            calls.append((repo, ref, path))
            return uv_lock(("widget", "1.0.0"))
        self.run_main(ROW + "\n" + ROW + "\n", fetch)
        self.assertEqual(calls, [("acme/secret-widget-repo", "main", "uv.lock")])

    def test_unsupported_manifest_is_not_fetched(self):
        calls = []
        row = ROW.replace("\tuv.lock\t", "\tpackage-lock.json\t")
        rc, out, _ = self.run_main(row + "\n", lambda *a: calls.append(a))
        self.assertEqual(calls, [])
        self.assertTrue(out.endswith("\topen\n"))

    def test_failed_fetch_is_open_and_never_names_the_repo(self):
        rc, out, err = self.run_main(ROW + "\n", lambda repo, ref, path: None)
        self.assertEqual(rc, 0)
        self.assertEqual(out, "private-03\tdependabot\thigh\twidget\t2026-11-01\topen\n")
        self.assertNotIn("secret-widget-repo", out + err)

    def test_malformed_row_fails_loudly(self):
        rc, _, err = self.run_main("only\tthree\tcols\n", lambda *a: None)
        self.assertNotEqual(rc, 0)
        self.assertNotIn("secret-widget-repo", err)


if __name__ == "__main__":
    unittest.main()
