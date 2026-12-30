import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mergeguard.engine import analyze  # noqa: E402

COMPOSER = json.dumps({"require": {"php": "^8.2", "laravel/framework": "^11.0"}})


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout


def write(repo, files):
    for name, content in files.items():
        path = repo / name
        if content is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


@pytest.fixture
def make_repo(tmp_path):
    """make_repo(base_files, changes) -> repo with branches `main` and `pr` (None deletes)."""
    def make(base, changes):
        repo = tmp_path / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        write(repo, {"composer.json": COMPOSER, **base})
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "base")
        git(repo, "checkout", "-qb", "pr")
        write(repo, changes)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "change")
        git(repo, "checkout", "-q", "main")
        return repo
    return make


@pytest.fixture
def run(make_repo):
    def _run(base, changes):
        report = analyze(str(make_repo(base, changes)), "main", "pr", "tokenizer", use_phpstan=False)
        assert not [w for w in report["warnings"] if "crashed" in w], report["warnings"]
        return report["findings"]
    return _run


@pytest.fixture(scope="session")
def php_required():
    if not shutil.which("php"):
        pytest.fail("PHP is required to run these tests")
