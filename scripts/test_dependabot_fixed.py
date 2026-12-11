"""Unit tests for dependabot_fixed, the fixed-on-main check estate-status.sh runs on each repo's
open Dependabot alerts.

Run from the worktree root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

Fixtures are synthetic (widget, acme/*), not any real owner, repo or package.
"""
import io
import json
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


def package_lock(*entries, root_name="acme-app"):
    """A minimal package-lock.json (lockfileVersion 3) with the given (path, entry) packages."""
    packages = {"": {"name": root_name, "version": "1.0.0"}}
    packages.update(entries)
    return json.dumps({"name": root_name, "lockfileVersion": 3, "requires": True, "packages": packages})


def classify(content, package, vrange, manifest="uv.lock", ecosystem="pip"):
    return df.classify(ecosystem, manifest, content, package, vrange)


def classify_npm(content, package, vrange, manifest="package-lock.json"):
    return df.classify("npm", manifest, content, package, vrange)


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

    def test_suffix_on_the_boundary_release_stays_open(self):
        for ver in ("2.11.0.post1", "2.11.0+local.7", "2.11.0.dev3"):
            with self.subTest(ver=ver):
                self.assertEqual(classify(uv_lock(("widget", ver)), "widget", "< 2.11.0"), "open")

    def test_suffix_on_another_release_is_ordered(self):
        self.assertEqual(classify(uv_lock(("widget", "2.10.0.post1")), "widget", "< 2.11.0"), "open")
        self.assertEqual(classify(uv_lock(("widget", "2.12.0.dev1")), "widget", "< 2.11.0"), "fixed-on-main")
        self.assertEqual(classify(uv_lock(("widget", "2.12.0+local")), "widget", "< 2.11.0"), "fixed-on-main")

    def test_epoch_version_stays_open(self):
        self.assertEqual(classify(uv_lock(("widget", "1!1.0.0")), "widget", "< 2.0.0"), "open")
        self.assertEqual(classify(uv_lock(("widget", "3.0.0")), "widget", "< 1!2.0.0"), "open")

    def test_unknown_clause_anywhere_in_the_range_keeps_it_open(self):
        lock = uv_lock(("widget", "0.5.0"))
        self.assertEqual(classify(lock, "widget", ">= 1.0.0, ~> 2.0"), "open")
        self.assertEqual(classify(lock, "widget", "~> 2.0, >= 1.0.0"), "open")

    def test_unsupported_manifest_stays_open(self):
        lock = uv_lock(("widget", "9.0.0"))
        self.assertEqual(classify(lock, "widget", "< 1.0.0", manifest="pyproject.toml"), "open")
        self.assertEqual(classify(lock, "widget", "< 1.0.0", manifest="sub/yarn.lock", ecosystem="npm"), "open")

    def test_lockfile_of_the_other_ecosystem_stays_open(self):
        self.assertEqual(classify(uv_lock(("widget", "9.0.0")), "widget", "< 1.0.0", ecosystem="npm"), "open")
        npm = package_lock(("node_modules/widget", {"version": "9.0.0"}))
        self.assertEqual(classify(npm, "widget", "< 1.0.0", manifest="package-lock.json"), "open")

    def test_uv_lock_in_a_subdirectory(self):
        self.assertEqual(classify(uv_lock(("widget", "2.0.0")), "widget", "< 1.0.0", manifest="app/uv.lock"),
                         "fixed-on-main")

    def test_broken_or_missing_lock_stays_open(self):
        self.assertEqual(classify("[[package]\nname =", "widget", "< 1.0.0"), "open")
        self.assertEqual(classify(None, "widget", "< 1.0.0"), "open")


class NpmClassifyTest(unittest.TestCase):
    def test_resolved_inside_range_is_open(self):
        lock = package_lock(("node_modules/widget", {"version": "4.17.20"}))
        self.assertEqual(classify_npm(lock, "widget", "< 4.17.21"), "open")

    def test_resolved_at_first_patched_is_fixed(self):
        lock = package_lock(("node_modules/widget", {"version": "4.17.21"}))
        self.assertEqual(classify_npm(lock, "widget", "< 4.17.21"), "fixed-on-main")

    def test_nested_vulnerable_copy_keeps_it_open(self):
        lock = package_lock(("node_modules/widget", {"version": "5.0.9"}),
                            ("node_modules/gadget/node_modules/widget", {"version": "5.0.6"}))
        self.assertEqual(classify_npm(lock, "widget", ">= 4.0.0, < 5.0.8"), "open")

    def test_all_copies_patched_is_fixed(self):
        lock = package_lock(("node_modules/widget", {"version": "5.0.9"}),
                            ("node_modules/gadget/node_modules/widget", {"version": "3.1.2"}))
        self.assertEqual(classify_npm(lock, "widget", ">= 4.0.0, < 5.0.8"), "fixed-on-main")

    def test_scoped_package(self):
        lock = package_lock(("node_modules/@acme/widget", {"version": "1.8.1"}))
        self.assertEqual(classify_npm(lock, "@acme/widget", "<= 1.8.0"), "fixed-on-main")
        self.assertEqual(classify_npm(lock, "widget", "<= 1.8.0"), "open")

    def test_aliased_install_counts_under_its_real_name(self):
        # `"old-widget": "npm:widget@1.0.0"` installs widget under node_modules/old-widget.
        lock = package_lock(("node_modules/widget", {"version": "2.0.0"}),
                            ("node_modules/old-widget", {"name": "widget", "version": "1.0.0"}))
        self.assertEqual(classify_npm(lock, "widget", "< 2.0.0"), "open")

    def test_names_are_not_normalised(self):
        lock = package_lock(("node_modules/widget_core", {"version": "9.0.0"}))
        self.assertEqual(classify_npm(lock, "widget-core", "< 1.0.0"), "open")

    def test_root_project_is_not_a_dependency(self):
        lock = package_lock(("node_modules/widget", {"version": "2.0.0"}), root_name="widget")
        self.assertEqual(classify_npm(lock, "widget", "< 2.0.0"), "fixed-on-main")

    def test_workspace_link_without_a_version_stays_open(self):
        lock = package_lock(("node_modules/widget", {"resolved": "packages/widget", "link": True}),
                            ("packages/widget", {"name": "widget", "version": "9.0.0"}))
        self.assertEqual(classify_npm(lock, "widget", "< 1.0.0"), "open")

    def test_prerelease_of_the_boundary_stays_open(self):
        lock = package_lock(("node_modules/widget", {"version": "2.0.0-rc.1"}))
        self.assertEqual(classify_npm(lock, "widget", "< 2.0.0"), "open")

    def test_lock_in_a_subdirectory(self):
        lock = package_lock(("node_modules/widget", {"version": "2.0.0"}))
        self.assertEqual(classify_npm(lock, "widget", "< 1.0.0", manifest="web/package-lock.json"), "fixed-on-main")

    def test_lockfile_v1_without_packages_stays_open(self):
        v1 = json.dumps({"lockfileVersion": 1, "dependencies": {"widget": {"version": "9.0.0"}}})
        self.assertEqual(classify_npm(v1, "widget", "< 1.0.0"), "open")

    def test_broken_or_missing_lock_stays_open(self):
        for content in ('{"packages": {', "[]", None):
            with self.subTest(content=content):
                self.assertEqual(classify_npm(content, "widget", "< 1.0.0"), "open")


ROW = "private-03\tdependabot\thigh\twidget\t2026-11-01\tpip\tuv.lock\t< 2.0.0"
NPM_ROW = "private-03\tdependabot\thigh\twidget\t2026-11-01\tnpm\tweb/package-lock.json\t< 2.0.0"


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

    def test_npm_lock_fetched_once_and_classified(self):
        calls = []

        def fetch(repo, ref, path):
            calls.append(path)
            return package_lock(("node_modules/widget", {"version": "2.0.1"}))
        rc, out, _ = self.run_main(NPM_ROW + "\n" + NPM_ROW + "\n", fetch)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["web/package-lock.json"])
        self.assertEqual(out.splitlines(), ["private-03\tdependabot\thigh\twidget\t2026-11-01\tfixed-on-main"] * 2)

    def test_null_range_row_stays_open(self):
        # gh's --jq @tsv writes a null vulnerable_version_range as an empty last column.
        row = ROW.rsplit("\t", 1)[0] + "\t"
        rc, out, _ = self.run_main(row + "\n", lambda repo, ref, path: uv_lock(("widget", "9.9.9")))
        self.assertEqual(rc, 0)
        self.assertEqual(out, "private-03\tdependabot\thigh\twidget\t2026-11-01\topen\n")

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
