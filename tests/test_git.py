import pytest

from conftest import git
from mergeguard import MergeGuardError
from mergeguard.gitrepo import GitRepo

BODY = "<?php\nclass Keep\n{\n    public function a() { return 1; }\n    public function b() { return 2; }\n}\n"


def test_statuses_and_changed_lines(make_repo):
    repo = make_repo(
        {"a.php": "<?php\n$x = 1;\n$y = 2;\n", "gone.php": "<?php\n", "old name.php": BODY},
        {"a.php": "<?php\n$x = 1;\n$y = 3;\n", "gone.php": None, "new.php": "<?php\n// new\n",
         "old name.php": None, "renamed.php": BODY})
    git_repo = GitRepo(repo)
    changes = {c.path: c for c in git_repo.diff(git_repo.resolve("main"), git_repo.resolve("pr"))}
    assert changes["a.php"].status == "modified"
    assert changes["a.php"].added_lines == [3] and changes["a.php"].removed_lines == [3]
    assert "+$y = 3;" in changes["a.php"].patch
    assert changes["gone.php"].status == "deleted"
    assert changes["new.php"].added_lines == [1, 2]
    assert changes["renamed.php"].status == "renamed"
    assert changes["renamed.php"].old_path == "old name.php"


def test_repository_is_not_modified(make_repo):
    from mergeguard.engine import analyze
    repo = make_repo({"app/A.php": "<?php\n"}, {"app/A.php": "<?php\n$a = 1;\n"})

    def snapshot():
        return {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in repo.rglob("*") if p.is_file()}

    before = snapshot()
    analyze(str(repo), "main", "pr", "tokenizer", use_phpstan=False)
    assert snapshot() == before


@pytest.mark.parametrize("ref", ["nope", "--output=/tmp/x", "main..pr", ""])
def test_bad_refs_are_rejected(make_repo, ref):
    repo = make_repo({"a.php": "<?php\n"}, {"a.php": "<?php\n\n"})
    with pytest.raises(MergeGuardError):
        GitRepo(repo).resolve(ref)


def test_hostile_external_diff_is_not_run(make_repo, tmp_path):
    repo = make_repo({"a.php": "<?php\n"}, {"a.php": "<?php\n$a=1;\n"})
    marker = tmp_path / "pwned"
    git(repo, "config", "diff.external", f"touch {marker}")
    git(repo, "config", "core.fsmonitor", f"touch {marker}")
    git_repo = GitRepo(repo)
    git_repo.diff(git_repo.resolve("main"), git_repo.resolve("pr"))
    assert not marker.exists()


def test_uses_merge_base_and_warns(make_repo):
    from mergeguard.engine import analyze
    repo = make_repo({"app/A.php": "<?php\n"}, {"app/B.php": "<?php\n"})
    (repo / "app/C.php").write_text("<?php\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "main moves on")
    report = analyze(str(repo), "main", "pr", "tokenizer", use_phpstan=False)
    assert [f["path"] for f in report["changed_files"]] == ["app/B.php"]
    assert any("lacks" in w for w in report["warnings"])
