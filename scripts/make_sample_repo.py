#!/usr/bin/env python3
"""Creates a sample Laravel 11 Git repository with a deliberate regression.

`main` has User::orders() as hasMany. `feature/example` changes it to hasOne and
leaves the code that expects a collection untouched.

Usage: python scripts/make_sample_repo.py [destination]
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "samples" / "laravel11"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Sample", "-c", "user.email=sample@example.com",
                    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                   check=True, capture_output=True)


def create(destination: Path) -> Path:
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit(f"{destination} is not empty; choose a new directory")
    shutil.copytree(SOURCE, destination, dirs_exist_ok=True)
    git(destination, "init", "-q", "-b", "main")
    git(destination, "add", "-A")
    git(destination, "commit", "-qm", "Sample Laravel 11 application")
    git(destination, "checkout", "-qb", "feature/example")
    model = destination / "app/Models/User.php"
    code = model.read_text()
    code = code.replace("public function orders(): HasMany", "public function orders(): HasOne")
    code = code.replace("$this->hasMany(Order::class)", "$this->hasOne(Order::class)")
    code = code.replace("use Illuminate\\Database\\Eloquent\\Relations\\HasMany;",
                        "use Illuminate\\Database\\Eloquent\\Relations\\HasOne;")
    model.write_text(code)
    git(destination, "commit", "-qam", "Change User::orders to hasOne")
    git(destination, "checkout", "-q", "main")
    return destination


if __name__ == "__main__":
    print(create(Path(sys.argv[1] if len(sys.argv) > 1 else "sample-app").resolve()))
