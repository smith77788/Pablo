"""Run check.sh's exact list of tests without repeatedly scanning tests/."""

import configparser
import os
from pathlib import Path
import sys

import pytest


def directory_selection(root, files):
    """Only use the one-pass path for the repository's usual file selectors."""
    if any(os.environ.get(name) for name in (
        "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "INFRAGRAM_TEST_SHARD",
    )):
        return False
    ini = root / "pytest.ini"
    if not ini.is_file() or any((root / name).exists() for name in (
        "pytest.toml", ".pytest.toml", ".pytest.ini",
    )):
        return False
    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read(ini, encoding="utf-8")
    except (OSError, configparser.Error):
        return False
    if (config.get("pytest", "python_files", fallback="").split() != ["test_*.py"]
            or config.get("pytest", "addopts", fallback="").strip() not in {"", "-q"}
            or config.has_option("pytest", "norecursedirs")):
        return False
    if not files or files != sorted(set(files)):
        return False
    for name in files:
        path = Path(name)
        if (path.parent != Path("tests") or not path.match("test_*.py")
                or path.as_posix() != name or path.resolve().parent != root / "tests"
                or not path.is_file()):
            return False
    return True


class ExactSelection:
    def __init__(self, root, files):
        self.root = root / "tests"
        self.paths = frozenset(root / name for name in files)
        self.expected = frozenset(files)
        self.seen = set()

    def pytest_ignore_collect(self, collection_path, config):
        if collection_path.parent == self.root and collection_path not in self.paths:
            return True
        return None

    def pytest_collectreport(self, report):
        # A skipped or empty module still receives a collection report.
        if report.nodeid in self.expected:
            self.seen.add(report.nodeid)

    def pytest_collection_finish(self, session):
        if session.testsfailed:
            return  # Preserve original collection errors.
        missing = self.expected - self.seen
        unexpected = {str(item.path) for item in session.items if item.path not in self.paths}
        if missing or unexpected:
            raise pytest.UsageError(
                "Exact selection differs; missing: "
                + ", ".join(sorted(missing))
                + "; unexpected: "
                + ", ".join(sorted(unexpected))
            )


def main(args):
    collect_only = bool(args and args[0] == "--collect-only")
    files = args[1:] if collect_only else args
    flags = ["-q", "-p", "no:cacheprovider"]
    if collect_only:
        flags.extend(("--collect-only", "-q"))
    root = Path.cwd().resolve()
    if not files:
        print("check pytest: selected file list is empty", file=sys.stderr)
        return int(pytest.ExitCode.USAGE_ERROR)
    if not directory_selection(root, files):
        return int(pytest.main([*flags, *files]))
    return int(pytest.main([*flags, "tests/"], plugins=[ExactSelection(root, files)]))


if __name__ == "__main__":
    # Equivalent to python -m pytest: project imports start at the project root.
    sys.path.insert(0, os.getcwd())
    raise SystemExit(main(sys.argv[1:]))
