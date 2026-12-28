"""Isolated Pytest projects for the check.sh selection contract."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).with_name("check_pytest_selection.py").resolve()


class SelectionTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.create("pytest.ini", "[pytest]\npython_files = test_*.py\naddopts = -q\n")
        self.create(
            "tests/conftest.py",
            "import json\nfrom pathlib import Path\n"
            "def pytest_collection_finish(session):\n"
            "    Path('nodes.json').write_text(json.dumps([i.nodeid for i in session.items]))\n",
        )
        self.env = {k: v for k, v in os.environ.items()
                    if not (k.startswith("PYTEST_") or k == "INFRAGRAM_TEST_SHARD")}
        self.env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"

    def create(self, name, contents):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents, encoding="utf-8")

    def command(self, files, fast=True):
        prefix = [str(RUNNER)] if fast else ["-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"]
        if fast:
            prefix.append("--collect-only")
        capture = self.root / "nodes.json"
        capture.unlink(missing_ok=True)
        p = subprocess.run([sys.executable, *prefix, *files], cwd=self.root, env=self.env,
                           text=True, capture_output=True, timeout=15, check=False)
        nodes = json.loads(capture.read_text()) if capture.is_file() else []
        return p, nodes

    def test_exact_nodes_with_empty_skip_and_unselected_import_guard(self):
        self.create("tests/test_a.py", "import pytest\n@pytest.mark.parametrize('case',[4,5])\n"
                                     "def test_case(case): assert case\n")
        self.create("tests/test_b.py", "def test_other(): assert True\n")
        self.create("tests/test_empty.py", "VALUE = True\n")
        self.create("tests/test_skip.py", "import pytest\npytest.skip('fixture skip', allow_module_level=True)\n")
        self.create("tests/test_z_poison.py", "raise RuntimeError('must not be imported')\n")
        files = [f"tests/test_{part}.py" for part in ("a", "b", "empty", "skip")]
        old, expected = self.command(files, False)
        new, got = self.command(files)
        self.assertEqual((old.returncode, new.returncode), (0, 0), new.stdout + new.stderr)
        self.assertEqual(got, expected)
        self.assertEqual(len(got), 3)

    def test_import_error_keeps_nonzero_status(self):
        self.create("tests/test_bad.py", "raise RuntimeError('fixture import failure')\n")
        self.create("tests/test_good.py", "def test_ok(): assert True\n")
        files = ["tests/test_bad.py", "tests/test_good.py"]
        old, _ = self.command(files, False)
        new, _ = self.command(files)
        self.assertEqual(new.returncode, old.returncode)
        self.assertNotEqual(new.returncode, 0)
        self.assertIn("fixture import failure", new.stdout + new.stderr)

    def test_changed_ignore_hook_cannot_silently_drop_selected_file(self):
        self.create("tests/conftest.py", "collect_ignore = ['test_a.py']\n")
        self.create("tests/test_a.py", "def test_a(): assert True\n")
        self.create("tests/test_b.py", "def test_b(): assert True\n")
        files = ["tests/test_a.py", "tests/test_b.py"]
        old, _ = self.command(files, False)
        new, _ = self.command(files)
        self.assertEqual(old.returncode, 0)
        self.assertNotEqual(new.returncode, 0)
        self.assertIn("missing: tests/test_a.py", new.stdout + new.stderr)

    def test_custom_pattern_and_nested_files_fall_back(self):
        self.create("pytest.ini", "[pytest]\npython_files = *_spec.py\n")
        self.create("tests/nested/conftest.py", "import pytest\n@pytest.fixture\ndef supplied(): return 5\n")
        self.create("tests/nested/test_chosen.py", "def test_choice(supplied): assert supplied == 5\n")
        files = ["tests/nested/test_chosen.py"]
        old, expected = self.command(files, False)
        new, actual = self.command(files)
        self.assertEqual((old.returncode, new.returncode), (0, 0), new.stdout + new.stderr)
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 1)

    def test_other_config_discovery_uses_explicit_cli(self):
        self.create("pytest.toml", "[pytest]\npython_files = ['*_spec.py']\n")
        self.create("tests/test_chosen.py", "def test_choice(): assert True\n")
        files = ["tests/test_chosen.py"]
        old, expected = self.command(files, False)
        new, actual = self.command(files)
        self.assertEqual((old.returncode, new.returncode), (0, 0), new.stdout + new.stderr)
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 1)

    def test_missing_and_empty_requests_fail(self):
        missing, _ = self.command(["tests/test_missing.py"])
        empty, _ = self.command([])
        self.assertNotEqual(missing.returncode, 0)
        self.assertNotEqual(empty.returncode, 0)
        self.assertIn("file list is empty", empty.stderr)


if __name__ == "__main__":
    unittest.main()
