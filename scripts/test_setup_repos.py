"""Tests for the `setup_repos` Makefile target, run in a throwaway polyforge root.

Run from the repo root:

    python3 -m unittest discover -s scripts -p 'test_*.py' -v

Each test copies the Makefile and the two scripts the recipe sources into a temp dir, writes a
config/repos.conf for fake sibling repos, and runs `make setup_repos` there with HOME in the temp
dir. A repo's setup leaves a marker file, so a test can see what ran.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
DEVCONTAINER = '{"onCreateCommand": "touch oncreate.ran", "postCreateCommand": "touch postcreate.ran"}'


class SetupReposTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        forge = self.tmp / "forge"
        (forge / "scripts").mkdir(parents=True)
        (forge / "config").mkdir()
        shutil.copy(ROOT / "Makefile", forge)
        for s in ("colors.sh", "load-workspace-repos.sh"):
            shutil.copy(ROOT / "scripts" / s, forge / "scripts")
        self.forge = forge
        self.home = self.tmp / "home"
        self.home.mkdir()

    def repo(self, name, makefile=None, devcontainer=None):
        path = self.tmp / "owner" / name
        path.mkdir(parents=True)
        if makefile is not None:
            (path / "Makefile").write_text(makefile)
        if devcontainer is not None:
            (path / ".devcontainer").mkdir()
            (path / ".devcontainer" / "devcontainer.json").write_text(devcontainer)
        return path

    def run_setup(self, *names):
        (self.forge / "config" / "repos.conf").write_text("".join(f"owner/{n}:{n}\n" for n in names))
        env = {**os.environ, "HOME": str(self.home)}
        return subprocess.run(["make", "--no-print-directory", "setup_repos"], cwd=self.forge, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_devcontainer_commands_no_longer_run(self):
        repo = self.repo("dc-only", devcontainer=DEVCONTAINER)
        r = self.run_setup("dc-only")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((repo / "oncreate.ran").exists())
        self.assertFalse((repo / "postcreate.ran").exists())
        self.assertIn("dc-only: no make setup target, skipping", r.stdout + r.stderr)

    def test_make_setup_target_runs(self):
        repo = self.repo("with-setup", makefile="setup:\n\ttouch setup.ran\n", devcontainer=DEVCONTAINER)
        r = self.run_setup("with-setup")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((repo / "setup.ran").exists())
        self.assertFalse((repo / "oncreate.ran").exists())

    def test_failed_setup_does_not_stop_the_next_repo(self):
        self.repo("broken", makefile="setup:\n\tfalse\n")
        ok = self.repo("ok", makefile="setup:\n\ttouch setup.ran\n")
        r = self.run_setup("broken", "ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("broken: setup failed", r.stdout + r.stderr)
        self.assertTrue((ok / "setup.ran").exists())


if __name__ == "__main__":
    unittest.main()
