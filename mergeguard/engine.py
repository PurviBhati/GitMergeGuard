"""Orchestrates one analysis run."""
from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone

from . import MergeGuardError, __version__, phpstan
from .findings import SEVERITIES, Finding, Location, sort_key
from .gitrepo import GitRepo
from .index import Index
from .php import parser
from .project import inspect_project
from .rules import Context, all_rules

_SCAN_DIRS = ("app/", "routes/", "resources/views/", "database/", "config/", "bootstrap/app.php", "tests/")
MAX_FILES = 8000


def _load(repo: GitRepo, commit: str, prefix: str, backend: str):
    files = [f[len(prefix):] for f in repo.list_files(commit) if f.startswith(prefix)]
    wanted = [f for f in files if f.endswith(".php") and f.startswith(_SCAN_DIRS)]
    if len(wanted) > MAX_FILES:
        raise MergeGuardError(f"Too many PHP files to analyze ({len(wanted)} > {MAX_FILES})")
    raw = repo.read_files(commit, [prefix + f for f in wanted + ["composer.json", "composer.lock"]])
    contents = {k[len(prefix):]: v for k, v in raw.items()}
    sources = {f: contents[f] for f in wanted if f in contents}
    parsed, used = parser.parse_sources(sources, backend)
    skipped = sorted(set(wanted) - set(sources))
    return files, contents, Index(parsed, sources), used, skipped


def _load_working_tree(repo: GitRepo, prefix: str, backend: str):
    files = [path[len(prefix):] for path in repo.working_files() if path.startswith(prefix)]
    wanted = [path for path in files if path.endswith(".php") and path.startswith(_SCAN_DIRS)]
    if len(wanted) > MAX_FILES:
        raise MergeGuardError(f"Too many PHP files to analyze ({len(wanted)} > {MAX_FILES})")
    raw_paths = [prefix + path for path in wanted + ["composer.json", "composer.lock"]]
    raw = repo.read_working_files(raw_paths)
    contents = {path[len(prefix):]: value for path, value in raw.items()}
    sources = {path: contents[path] for path in wanted if path in contents}
    parsed, used = parser.parse_sources(sources, backend)
    skipped = sorted(set(wanted) - set(sources))
    return files, contents, Index(parsed, sources), used, skipped


def _detect_prefix(repo: GitRepo) -> str:
    """Supports being pointed at a Laravel app inside a larger repository."""
    rel = repo.path.relative_to(repo.root).as_posix()
    return "" if rel == "." else rel + "/"


def analyze(repository_path: str, base_branch: str, target_branch: str, backend: str = "auto",
            use_phpstan: bool = True, include_working_tree: bool = False) -> dict:
    repo = GitRepo(repository_path)
    base_tip, target = repo.resolve(base_branch), repo.resolve(target_branch)
    if include_working_tree and repo.resolve("HEAD") != target:
        raise MergeGuardError(
            f"Working-tree analysis requires the checkout to be on {target_branch}. "
            "Check out that branch, then analyze again."
        )
    base = repo.merge_base(base_tip, target)   # same comparison a GitHub PR shows
    prefix = _detect_prefix(repo)
    warnings: list[str] = []
    not_checked_reasons: dict[str, str] = {}
    if base != base_tip:
        behind = repo.commits_behind(base_tip, target)
        if target == base and include_working_tree:
            warnings.append(f"Branch is {behind} commits behind {base_branch}. Local changes in this scan are checked against the latest {base_branch} code.")
        elif target == base:
            warnings.append(f"Branch is {behind} commits behind {base_branch}. This scan did not include changes on {base_branch} that are absent from {target_branch}. Update the branch and rerun for full coverage.")
        else:
            warnings.append(f"Branch is {behind} commits behind {base_branch}. This scan did not include changes on {base_branch} that are absent from {target_branch}. Update the branch and rerun for full coverage.")

    changes = []
    raw_changes = repo.diff_working_tree(base) if include_working_tree else repo.diff(base, target)
    for change in raw_changes:
        if not change.path.startswith(prefix):
            continue
        change.path = change.path[len(prefix):]
        change.old_path = change.old_path[len(prefix):] if change.old_path else None
        changes.append(change)

    if include_working_tree:
        base_files, base_contents, base_index, used, skipped = _load(repo, base_tip, prefix, backend)
        target_contents = dict(base_contents)
        target_files = set(base_files)
        changed_paths = {path for change in changes for path in
                         (change.path, change.old_path) if path}
        ancestor_raw = repo.read_files(base, [prefix + path for path in changed_paths])
        latest_raw = repo.read_files(base_tip, [prefix + path for path in changed_paths])
        work_raw = repo.read_working_files([prefix + path for path in changed_paths])
        work_raw = {path[len(prefix):]: value for path, value in work_raw.items()}
        latest_raw = {path[len(prefix):]: value for path, value in latest_raw.items()}
        ancestor_raw = {path[len(prefix):]: value for path, value in ancestor_raw.items()}
        conflict_paths = []
        deleted_paths = {change.path for change in changes if change.status == "deleted"}
        deleted_paths.update(change.old_path for change in changes if change.status == "renamed" and change.old_path)
        for path in changed_paths:
            ancestor_text = ancestor_raw.get(path)
            latest_text = latest_raw.get(path)
            target_text = None if path in deleted_paths else work_raw.get(path)
            if target_text is None and path not in deleted_paths:
                reason = "MergeGuard could not read this file for the comparison."
                warnings.append(f"{path} was not checked: {reason}")
                not_checked_reasons[path] = reason
                continue
            if ancestor_text == latest_text:
                merged = target_text
            elif target_text == ancestor_text:
                merged = latest_text
            elif target_text == latest_text:
                merged = target_text
            elif target_text is None:
                conflict_paths.append(path)
                merged = latest_text
            elif latest_text is None:
                conflict_paths.append(path)
                merged = target_text
            else:
                merged, conflicted = repo.merge_text(ancestor_text or "", latest_text, target_text)
                if conflicted:
                    conflict_paths.append(path)
                    merged = latest_text
            if merged is None:
                target_files.discard(path)
                target_contents.pop(path, None)
            else:
                target_files.add(path)
                target_contents[path] = merged
        if conflict_paths:
            for path in sorted(set(conflict_paths)):
                reason = "The scanner could not overlay this file with the base version, so it analyzed the base version for this file. Reconcile the file and rerun for full coverage."
                not_checked_reasons[path] = reason
        wanted = [path for path in target_files if path.endswith(".php") and path.startswith(_SCAN_DIRS)]
        sources = {path: target_contents[path] for path in wanted if path in target_contents}
        parsed, used = parser.parse_sources(sources, backend)
        target_index = Index(parsed, sources)
        files, contents = sorted(target_files), target_contents
    else:
        _, _, base_index, used, _ = _load(repo, base, prefix, backend)
        files, contents, target_index, used, skipped = _load(repo, target, prefix, backend)
    project = inspect_project(files, contents, prefix)
    if skipped:
        warnings.append(f"Skipped unreadable or oversized files: {', '.join(skipped[:10])}")
        for path in skipped:
            if path in {change.path for change in changes}:
                not_checked_reasons[path] = "The file could not be read or exceeded the analysis size limit."

    findings: list[Finding] = []
    changed_php = {c.path for c in changes if c.status != "deleted" and c.path.endswith(".php")}
    for path, php in target_index.files.items():
        error = php.error
        if not error and path in changed_php and not path.endswith(".blade.php"):
            message = parser.lint(target_index.sources[path])
            if message:
                match = re.search(r"on line (\d+)", message)
                error = {"message": message, "line": int(match.group(1)) if match else 1}
        if not error:
            continue
        if path.endswith(".blade.php"):
            reason = "Blade templates are not analyzed for code impact yet."
            warnings.append(f"{path} was not checked: {reason}")
            not_checked_reasons[path] = reason
        elif path in changed_php:
            where = Location(path, error["line"])
            findings.append(Finding(
                "MG000", "critical", "PHP syntax or compile error", error["message"], where, where,
                "Fix the error.", "high", "confirmed_error",
                {"code": target_index.line_text(path, error["line"])}))
        else:
            warnings.append(f"Could not parse unchanged file {path}: {error['message']}")

    context = Context(base_index, target_index, changes)
    for rule in all_rules():
        try:
            findings.extend(rule(context))
        except Exception as exc:   # one broken rule must not hide the others' results
            warnings.append(f"Rule {rule.__module__} crashed and was skipped: {type(exc).__name__}: {exc}")

    phpstan_status = "disabled"
    if use_phpstan:
        try:
            extra, phpstan_status = phpstan.run(base_index.sources, target_index.sources)
            findings.extend(extra)
        except subprocess.SubprocessError as exc:
            phpstan_status = f"failed: {exc}"

    unique = {}
    for f in findings:
        unique.setdefault((f.rule_id, f.title, f.affected.file, f.affected.line), f)
    findings = sorted(unique.values(), key=sort_key)

    review_files = []
    for change in changes:
        path = change.old_path if change.status == "deleted" and change.old_path else change.path
        reason = not_checked_reasons.get(path) or not_checked_reasons.get(change.path)
        scan_path = path
        if reason is None and (not scan_path.endswith(".php") or not scan_path.startswith(_SCAN_DIRS)):
            reason = "Automated code impact checks currently cover PHP files in app/, routes/, resources/views/, database/, config/, bootstrap/app.php, and tests/."
        if reason is None and change.status != "deleted" and path not in target_index.files:
            reason = "The changed PHP file was not available to the analyzer."
        review_files.append({"path": path, "status": "not_checked" if reason else "checked",
                             "reason": reason})
    checked_count = sum(item["status"] == "checked" for item in review_files)
    not_checked = [item for item in review_files if item["status"] == "not_checked"]

    return {
        "tool": {"name": "MergeGuard", "version": __version__},
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repository": str(repo.path),
        "comparison": {"base_branch": base_branch, "target_branch": target_branch,
                       "merge_base": base, "target_commit": target,
                       "target_has_unique_commits": target != base,
                       "target_is_behind_base": base != base_tip and target == base and not changes,
                       "includes_working_tree": include_working_tree,
                       "working_tree_has_changes": include_working_tree and bool(changes),
                       "branches_match": target == base_tip},
        "project": project,
        "engine": {"parser": used, "phpstan": phpstan_status},
        "warnings": warnings,
        "review": {"files_checked": checked_count, "files_not_checked": len(not_checked),
                   "not_checked": not_checked},
        "changed_files": [{"status": c.status, "path": c.path, "old_path": c.old_path,
                           "added_lines": c.added_lines, "removed_lines": c.removed_lines,
                           "review_status": review_files[index]["status"],
                           "review_reason": review_files[index]["reason"],
                           "diff": c.patch[:20000]} for index, c in enumerate(changes)],
        "summary": {
            "total": len(findings),
            "confirmed_errors": sum(f.kind == "confirmed_error" for f in findings),
            "potential_risks": sum(f.kind == "potential_risk" for f in findings),
            "by_severity": {s: sum(f.severity == s for f in findings) for s in SEVERITIES},
        },
        "findings": [f.to_dict() for f in findings],
    }
