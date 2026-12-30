"""Read-only access to a Git repository.

Only object-reading commands are used (rev-parse, merge-base, diff, ls-tree,
cat-file). Nothing is checked out, so no code from the analyzed branches ever
reaches the filesystem as an executable file.
"""
from __future__ import annotations

import os
import re
import subprocess
import difflib
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import MergeGuardError

# Settings that stop a hostile repository config from running programs.
_SAFE_CONFIG = [
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.quotepath=false",
    "-c", "protocol.allow=never",
]
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
MAX_FILE_BYTES = 1_000_000


@dataclass
class FileChange:
    status: str                 # added | modified | deleted | renamed
    path: str                   # path on the target side (base side if deleted)
    old_path: str | None        # path on the base side (None if added)
    added_lines: list[int] = field(default_factory=list)
    removed_lines: list[int] = field(default_factory=list)
    patch: str = ""


class GitRepo:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_dir():
            raise MergeGuardError(f"Repository path is not a directory: {self.path}")
        self.root = Path(self._git("rev-parse", "--show-toplevel").decode().strip())

    def _git(self, *args: str, stdin: bytes | None = None) -> bytes:
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1",
                   GIT_TERMINAL_PROMPT="0")
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.path), *_SAFE_CONFIG, *args],
                input=stdin, capture_output=True, env=env, timeout=120,
            )
        except FileNotFoundError:
            raise MergeGuardError("git is not installed or not on PATH")
        except subprocess.TimeoutExpired:
            raise MergeGuardError(f"git {args[0]} timed out")
        if proc.returncode != 0:
            message = proc.stderr.decode(errors="replace").strip()
            raise MergeGuardError(f"git {args[0]} failed: {message}")
        return proc.stdout

    def resolve(self, ref: str) -> str:
        if not ref or ref.startswith("-") or any(c.isspace() or c == "\0" for c in ref):
            raise MergeGuardError(f"Invalid branch name: {ref!r}")
        try:
            out = self._git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        except MergeGuardError:
            raise MergeGuardError(f"Unknown branch or commit: {ref}")
        return out.decode().strip()

    def branches(self) -> list[str]:
        """Return local branches and origin's remote-tracking branches."""
        out = self._git("for-each-ref", "--format=%(refname:short)",
                        "refs/heads", "refs/remotes/origin")
        return sorted({line for line in out.decode().splitlines()
                       if line and line != "origin/HEAD"})

    def merge_base(self, a: str, b: str) -> str:
        return self._git("merge-base", a, b).decode().strip()

    def commits_behind(self, base: str, target: str) -> int:
        return int(self._git("rev-list", "--count", f"{target}..{base}").decode().strip())

    def list_files(self, commit: str) -> list[str]:
        """Regular files only; symlinks and submodules are ignored."""
        out = self._git("ls-tree", "-r", "-z", "--full-tree", commit)
        files = []
        for entry in out.split(b"\0"):
            if entry:
                meta, name = entry.split(b"\t", 1)
                if meta.startswith(b"100"):
                    files.append(name.decode("utf-8", errors="replace"))
        return files

    def read_files(self, commit: str, paths: list[str]) -> dict[str, str]:
        """Batch-read blobs. Missing and oversized files are left out."""
        paths = [p for p in paths if "\n" not in p]
        if not paths:
            return {}
        request = "".join(f"{commit}:{p}\n" for p in paths).encode()
        out = self._git("cat-file", "--batch", stdin=request)
        result, pos = {}, 0
        for path in paths:
            end = out.index(b"\n", pos)
            header = out[pos:end].split()
            pos = end + 1
            if header[-1] == b"missing":
                continue
            size = int(header[-1])
            if header[-2] == b"blob" and size <= MAX_FILE_BYTES:
                result[path] = out[pos:pos + size].decode("utf-8", errors="replace")
            pos += size + 1
        return result

    def working_files(self) -> list[str]:
        """List tracked and non-ignored untracked regular files in the checkout."""
        raw = self._git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        result = []
        for item in raw.split(b"\0"):
            if not item:
                continue
            path = item.decode("utf-8", errors="replace")
            if "\n" in path:
                continue
            candidate = self.root / path
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(self.root)
                if candidate.is_file() and not candidate.is_symlink():
                    result.append(path)
            except (OSError, ValueError):
                continue
        return sorted(set(result))

    def read_working_files(self, paths: list[str]) -> dict[str, str]:
        """Read bounded regular files from the current working tree without following links outside it."""
        result = {}
        for path in paths:
            if "\n" in path or "\0" in path:
                continue
            candidate = self.root / path
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(self.root)
                if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size > MAX_FILE_BYTES:
                    continue
                result[path] = candidate.read_text(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                continue
        return result

    @staticmethod
    def merge_text(ancestor: str, current: str, other: str) -> tuple[str, bool]:
        """Three-way merge text in temporary files. Returns merged text and conflict flag."""
        with tempfile.TemporaryDirectory(prefix="mergeguard-merge-") as folder:
            paths = [Path(folder) / name for name in ("current", "ancestor", "other")]
            for path, value in zip(paths, (current, ancestor, other)):
                path.write_text(value, encoding="utf-8")
            proc = subprocess.run(["git", "merge-file", "-p", *(str(p) for p in paths)],
                                  capture_output=True, timeout=30)
            if proc.returncode > 1:
                raise MergeGuardError("Could not combine target changes with the latest base")
            return proc.stdout.decode("utf-8", errors="replace"), proc.returncode == 1

    def diff_working_tree(self, base: str) -> list[FileChange]:
        """Diff a commit against the index plus working tree, including non-ignored untracked files."""
        flags = ["--no-ext-diff", "--no-textconv", "--no-color", "--find-renames"]
        raw = self._git("diff", *flags, "--name-status", "-z", base, "--")
        parts = [part.decode("utf-8", errors="replace") for part in raw.split(b"\0") if part]
        changes: list[FileChange] = []
        seen = set()
        position = 0
        while position < len(parts):
            code = parts[position]
            if code.startswith(("R", "C")):
                old, new = parts[position + 1], parts[position + 2]
                change = FileChange("renamed" if code.startswith("R") else "added", new,
                                    old if code.startswith("R") else None)
                position += 3
            else:
                path = parts[position + 1]
                status = {"A": "added", "D": "deleted"}.get(code[0], "modified")
                change = FileChange(status, path, None if status == "added" else path)
                position += 2
            changes.append(change)
            seen.add(change.path)

        untracked = self._git("ls-files", "--others", "--exclude-standard", "-z")
        for raw_path in untracked.split(b"\0"):
            if not raw_path:
                continue
            path = raw_path.decode("utf-8", errors="replace")
            if path not in seen:
                changes.append(FileChange("added", path, None))

        for change in changes:
            if change.status == "added" and change.old_path is None:
                text = self.read_working_files([change.path]).get(change.path, "")
                patch = "" if "\0" in text else "".join(difflib.unified_diff([], text.splitlines(keepends=True),
                                                     fromfile="/dev/null", tofile=change.path, n=0))
            else:
                paths = sorted({path for path in (change.old_path, change.path) if path})
                patch = self._git("--literal-pathspecs", "diff", *flags, "--unified=0",
                                  base, "--", *paths).decode("utf-8", errors="replace")
            change.patch = patch
            for line in patch.splitlines():
                match = _HUNK.match(line)
                if match:
                    old_start, old_n, new_start, new_n = (int(value) if value else None
                                                           for value in match.groups())
                    old_n = 1 if old_n is None else old_n
                    new_n = 1 if new_n is None else new_n
                    change.removed_lines.extend(range(old_start, old_start + old_n))
                    change.added_lines.extend(range(new_start, new_start + new_n))
        return changes

    def diff(self, base: str, target: str) -> list[FileChange]:
        flags = ["--no-ext-diff", "--no-textconv", "--no-color", "--find-renames"]
        raw = self._git("diff", *flags, "--name-status", "-z", base, target)
        parts = [p.decode("utf-8", errors="replace") for p in raw.split(b"\0") if p]
        changes, i = [], 0
        while i < len(parts):
            code = parts[i][0]
            if code in "RC":
                old, new = parts[i + 1], parts[i + 2]
                changes.append(FileChange("renamed" if code == "R" else "added", new,
                                          old if code == "R" else None))
                i += 3
                continue
            path = parts[i + 1]
            status = {"A": "added", "D": "deleted"}.get(code, "modified")
            changes.append(FileChange(status, path, None if status == "added" else path))
            i += 2
        for change in changes:
            if change.path.endswith(".php"):
                self._fill_patch(change, base, target, flags)
        return changes

    def _fill_patch(self, change: FileChange, base: str, target: str, flags: list[str]) -> None:
        paths = sorted({p for p in (change.old_path, change.path) if p})
        patch = self._git("--literal-pathspecs", "diff", *flags, "--unified=0",
                          base, target, "--", *paths).decode("utf-8", errors="replace")
        change.patch = patch
        for line in patch.splitlines():
            m = _HUNK.match(line)
            if m:
                old_start, old_n, new_start, new_n = (int(g) if g else None for g in m.groups())
                old_n = 1 if old_n is None else old_n
                new_n = 1 if new_n is None else new_n
                change.removed_lines.extend(range(old_start, old_start + old_n))
                change.added_lines.extend(range(new_start, new_start + new_n))
