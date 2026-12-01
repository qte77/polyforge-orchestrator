"""Tests for setup-dotfiles.sh, run against a stub `git` that records each call.

Run from the repo root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

The stub never touches the network. A "clone" creates the target directory with the install.sh
given in STUB_INSTALL; that install.sh writes a marker file so a test can see it ran.
`remote get-url origin` prints STUB_ORIGIN.
"""
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent

STUB = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys
    a = sys.argv[1:]
    with open(os.environ["STUB_LOG"], "a") as f:
        f.write(json.dumps(a) + "\\n")
    if a[:1] == ["clone"]:
        dest = a[-1]
        if os.environ.get("STUB_CLONE_RC", "0") != "0":
            if os.environ.get("STUB_CLONE_LEAVE"):
                os.makedirs(os.path.join(dest, ".git"))
            sys.exit(int(os.environ["STUB_CLONE_RC"]))
        os.makedirs(os.path.join(dest, ".git"))
        if os.environ.get("STUB_INSTALL"):
            with open(os.path.join(dest, "install.sh"), "w") as f:
                f.write(os.environ["STUB_INSTALL"])
        sys.exit(0)
    if a[2:] == ["remote", "get-url", "origin"]:
        print(os.environ.get("STUB_ORIGIN", ""))
        sys.exit(0)
    if "pull" in a:
        sys.exit(int(os.environ.get("STUB_PULL_RC", "0")))
    sys.exit(1)
    """)

OK_INSTALL = 'echo ran > "$MARKER"\n'
ORIGIN = "https://github.com/acme/dotfiles.git"


class SetupDotfilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        # Managed repos live at ../owner/name from the polyforge checkout (load-workspace-repos.sh).
        self.poly = root / "work" / "polyforge"
        (self.poly / "scripts").mkdir(parents=True)
        for name in ("setup-dotfiles.sh", "colors.sh"):
            shutil.copy(HERE / name, self.poly / "scripts" / name)
        self.bin = root / "bin"
        self.bin.mkdir()
        (self.bin / "git").write_text(STUB)
        (self.bin / "git").chmod(0o755)
        self.log = root / "git.log"
        self.marker = root / "marker"
        self.target = root / "work" / "acme" / "dotfiles"

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, repo="acme/dotfiles", install=OK_INSTALL, **stub):
        env = {k: v for k, v in os.environ.items() if k != "DOTFILES_REPO"}
        env.update(PATH=f"{self.bin}:{os.environ['PATH']}", STUB_LOG=str(self.log),
                   STUB_INSTALL=install, STUB_ORIGIN=ORIGIN, MARKER=str(self.marker))
        env.update(stub)
        if repo is not None:
            env["DOTFILES_REPO"] = repo
        return subprocess.run(["bash", str(self.poly / "scripts" / "setup-dotfiles.sh")],
                              capture_output=True, text=True, env=env, timeout=60)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(ln) for ln in self.log.read_text().splitlines()]

    def test_unset_or_empty_is_a_noop_with_one_info_line(self):
        for repo in (None, ""):
            with self.subTest(repo=repo):
                r = self.run_script(repo=repo)
                self.assertEqual(r.returncode, 0)
                self.assertEqual(len(r.stdout.splitlines()), 1)
                self.assertIn("[info] DOTFILES_REPO", r.stdout)
                self.assertEqual(self.calls(), [])

    def test_value_that_is_not_owner_slash_name_is_refused(self):
        for repo in ("dotfiles", "../x", "acme/..", "-x/dotfiles", "acme/-x", ".acme/d",
                     "acme/dot files", "acme/d/extra", "https://example.com/acme/d", "acme/d\n",
                     "acme/d\nx", "--upload-pack=x", "--upload-pack=x/d", "ext::sh", "ext::sh/d",
                     "file:///x", "\u00e4cme/d", "acme/d\u00f6t"):
            with self.subTest(repo=repo):
                # Reason: a UTF-8 locale lets [A-Za-z] match letters like "ä" unless the script pins C.
                r = self.run_script(repo=repo, LC_ALL="en_US.utf8")
                self.assertEqual(r.returncode, 0)
                self.assertIn("[warn]", r.stdout)
                self.assertEqual(self.calls(), [])
                self.assertFalse(self.marker.exists())

    def test_absent_checkout_is_cloned_next_to_the_managed_repos_then_installed(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [["clone", "--quiet", "--",
                                         "https://github.com/acme/dotfiles.git", str(self.target)]])
        self.assertTrue(self.marker.exists())
        self.assertIn("[ok]", r.stdout)

    def test_existing_checkout_is_fast_forwarded_then_installed(self):
        (self.target / ".git").mkdir(parents=True)
        (self.target / "install.sh").write_text(OK_INSTALL)
        r = self.run_script()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.calls(), [["-C", str(self.target), "remote", "get-url", "origin"],
                                        ["-C", str(self.target), "pull", "--ff-only", "--quiet"]])
        self.assertTrue(self.marker.exists())

    def test_existing_checkout_of_another_origin_is_left_alone(self):
        (self.target / ".git").mkdir(parents=True)
        (self.target / "install.sh").write_text(OK_INSTALL)
        for origin in ("https://github.com/other/dotfiles.git", "git@github.com:acme/dotfiles.git", ""):
            with self.subTest(origin=origin):
                r = self.run_script(STUB_ORIGIN=origin)
                self.assertEqual(r.returncode, 0)
                self.assertIn("[warn]", r.stdout)
                self.assertNotIn(["-C", str(self.target), "pull", "--ff-only", "--quiet"], self.calls())
                self.assertFalse(self.marker.exists())

    def test_failed_fast_forward_warns_and_installs_the_checkout_as_it_is(self):
        (self.target / ".git").mkdir(parents=True)
        (self.target / "install.sh").write_text(OK_INSTALL)
        r = self.run_script(STUB_PULL_RC="1")
        self.assertEqual(r.returncode, 0)
        self.assertIn("[warn]", r.stdout)
        self.assertTrue(self.marker.exists())

    def test_existing_directory_that_is_not_a_checkout_is_left_alone(self):
        self.target.mkdir(parents=True)
        (self.target / "install.sh").write_text(OK_INSTALL)
        r = self.run_script()
        self.assertEqual(r.returncode, 0)
        self.assertIn("[warn]", r.stdout)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.marker.exists())

    def test_failed_clone_warns_and_installs_nothing(self):
        r = self.run_script(STUB_CLONE_RC="128")
        self.assertEqual(r.returncode, 0)
        self.assertIn("[warn]", r.stdout)
        self.assertFalse(self.marker.exists())

    def test_failed_clone_removes_what_it_created(self):
        r = self.run_script(STUB_CLONE_RC="128", STUB_CLONE_LEAVE="1")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.target.parent.exists())

    def test_failed_clone_keeps_an_owner_directory_that_was_already_there(self):
        sibling = self.target.parent / "other"
        sibling.mkdir(parents=True)
        r = self.run_script(STUB_CLONE_RC="128", STUB_CLONE_LEAVE="1")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(self.target.exists())
        self.assertTrue(sibling.is_dir())

    def test_missing_install_script_warns(self):
        r = self.run_script(install="")
        self.assertEqual(r.returncode, 0)
        self.assertIn("[warn]", r.stdout)
        self.assertIn("install.sh", r.stdout)

    def test_failing_install_script_warns(self):
        r = self.run_script(install="exit 3\n")
        self.assertEqual(r.returncode, 0)
        self.assertIn("[warn]", r.stdout)
        self.assertNotIn("[ok]", r.stdout)


class MakefileTest(unittest.TestCase):
    def test_setup_all_runs_setup_dotfiles_right_after_setup_uv(self):
        # Reason: an install.sh may need uv; setup_uv comes after clone_repos and setup_gh_auth.
        text = (ROOT / "Makefile").read_text()
        loop = text[text.index("setup_all:"):text.index("success \"Setup complete\"")].split()
        self.assertIn("setup_dotfiles", loop)
        self.assertEqual(loop.index("setup_dotfiles"), loop.index("setup_uv") + 1)
        self.assertLess(loop.index("clone_repos"), loop.index("setup_dotfiles"))


if __name__ == "__main__":
    unittest.main()
