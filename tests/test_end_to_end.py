"""Sample-project regression, CLI, HTTP API and the PHPStan wrapper."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from conftest import ROOT
from mergeguard import phpstan
from mergeguard.__main__ import main

sys.path.insert(0, str(ROOT / "scripts"))
from make_sample_repo import create  # noqa: E402


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    return create(tmp_path_factory.mktemp("sample") / "app")


def test_sample_regression_through_cli(sample, tmp_path):
    code = main(["analyze", str(sample), "--target", "feature/example", "--output", str(tmp_path),
                 "--parser", "tokenizer", "--no-phpstan", "--fail-on", "high"])
    assert code == 1
    report = json.loads((tmp_path / "report.json").read_text())
    hits = {(f["affected"]["file"], f["affected"]["line"]) for f in report["findings"]}
    assert hits == {
        ("app/Http/Controllers/UserController.php", 21),
        ("app/Http/Controllers/UserController.php", 22),
        ("app/Services/OrderReport.php", 14),
        ("app/Http/Resources/UserResource.php", 14),
        ("resources/views/users/show.blade.php", 3),
        ("resources/views/users/show.blade.php", 8),
    }
    assert {f["rule_id"] for f in report["findings"]} == {"MG001"}
    assert report["summary"]["confirmed_errors"] == 1
    assert "User::orders changed from hasMany to hasOne" in (tmp_path / "report.md").read_text()


def test_output_inside_repository_is_refused(sample):
    assert main(["analyze", str(sample), "--target", "feature/example",
                 "--output", str(sample / "out"), "--no-phpstan"]) == 2
    assert not (sample / "out").exists()


def _call(url, body=None, headers=None):
    request = urllib.request.Request(url, data=body, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


@pytest.fixture(scope="module")
def server(sample, tmp_path_factory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, MERGEGUARD_ALLOWED_ROOTS=str(sample.parent),
               MERGEGUARD_OUTPUT_DIR=str(tmp_path_factory.mktemp("reports")), NO_PROXY="127.0.0.1")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "mergeguard.api:app", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            _call(url + "/health")
            break
        except OSError:
            time.sleep(0.1)
    yield url
    proc.terminate()
    proc.wait(timeout=10)


def test_api(server, sample):
    status, body = _call(server + "/health")
    assert status == 200 and json.loads(body)["status"] == "ok"

    status, body = _call(server + "/")
    assert status == 200
    assert b"Breaking points &amp; warnings" in body
    assert _call(server + "/dashboard/styles.css")[0] == 200
    assert _call(server + "/dashboard/app.js")[0] == 200

    def analyze(payload, content_type="application/json"):
        return _call(server + "/analyze", json.dumps(payload).encode(), {"Content-Type": content_type})

    good = {"repository_path": str(sample), "base_branch": "main", "target_branch": "feature/example"}
    status, body = analyze(good)
    data = json.loads(body)
    assert status == 200 and data["summary"]["total"] >= 6 and "# MergeGuard report" in data["report_markdown"]
    assert analyze({**good, "target_branch": "missing"})[0] == 400
    assert analyze({**good, "repository_path": "/etc"})[0] == 400
    assert analyze({"repository_path": str(sample)})[0] == 422
    assert analyze(good, "text/plain")[0] in (415, 422)


def test_phpstan_wrapper_reports_only_new_errors(tmp_path, monkeypatch):
    """Uses a stand-in script: this checks the wrapper, not PHPStan itself."""
    fake = tmp_path / "phpstan.php"
    fake.write_text("""<?php
$f = getcwd() . '/code/app/A.php';
$messages = [['message' => 'old', 'line' => 1]];
if (str_contains(file_get_contents($f), 'broken')) $messages[] = ['message' => 'new', 'line' => 2];
echo json_encode(['files' => [$f => ['messages' => $messages]]]);
""")
    monkeypatch.setenv("MERGEGUARD_PHPSTAN", str(fake))
    findings, status = phpstan.run({"app/A.php": "<?php\n"}, {"app/A.php": "<?php\n// broken\n"})
    assert [(f.explanation, f.affected.line) for f in findings] == [("new", 2)]
    assert status.startswith("completed")


def test_repository_phpstan_is_never_used(monkeypatch, tmp_path):
    monkeypatch.delenv("MERGEGUARD_PHPSTAN", raising=False)
    monkeypatch.setattr(phpstan.parser, "TOOLS_DIR", tmp_path)
    assert phpstan.run({}, {}) == ([], "skipped: PHPStan is not installed in php-tools/")
