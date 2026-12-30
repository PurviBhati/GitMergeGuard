"""Persistent summary history for dashboard analyses."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path


def database_path() -> Path:
    configured = os.environ.get("MERGEGUARD_HISTORY_DB")
    if configured:
        return Path(configured).expanduser().resolve()
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return root / "MergeGuard" / "history.sqlite3"


def _connect() -> sqlite3.Connection:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("""
        CREATE TABLE IF NOT EXISTS analysis_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            generated_at TEXT NOT NULL,
            repository TEXT NOT NULL,
            base_branch TEXT NOT NULL,
            target_branch TEXT NOT NULL,
            findings_total INTEGER NOT NULL,
            confirmed_errors INTEGER NOT NULL,
            potential_risks INTEGER NOT NULL,
            by_severity_json TEXT NOT NULL,
            warnings_json TEXT NOT NULL,
            findings_json TEXT NOT NULL DEFAULT '[]'
        )
    """)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(analysis_history)")}
    if "findings_json" not in columns:
        connection.execute("ALTER TABLE analysis_history ADD COLUMN findings_json TEXT NOT NULL DEFAULT '[]'")
    return connection


def save_report(report: dict) -> int:
    comparison = report["comparison"]
    summary = report["summary"]
    with _connect() as connection:
        cursor = connection.execute("""
            INSERT INTO analysis_history (
                generated_at, repository, base_branch, target_branch, findings_total,
                confirmed_errors, potential_risks, by_severity_json, warnings_json, findings_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            report["generated_at"], report["repository"], comparison["base_branch"],
            comparison["target_branch"], summary["total"], summary["confirmed_errors"],
            summary["potential_risks"], json.dumps(summary["by_severity"]),
            json.dumps(report.get("warnings", [])),
            json.dumps([{
                "rule_id": finding["rule_id"],
                "severity": finding["severity"],
                "title": finding["title"],
                "kind": finding["kind"],
                "changed": finding["changed"],
                "affected": finding["affected"],
                "explanation": finding["explanation"],
                "suggested_fix": finding["suggested_fix"],
                "confidence": finding["confidence"],
            } for finding in report.get("findings", [])]),
        ))
        return int(cursor.lastrowid)


def list_reports(limit: int = 100) -> list[dict]:
    bounded_limit = min(max(int(limit), 1), 500)
    with _connect() as connection:
        rows = connection.execute("""
            SELECT id, generated_at, repository, base_branch, target_branch,
                   findings_total, confirmed_errors, potential_risks,
                   by_severity_json, warnings_json, findings_json
            FROM analysis_history
            ORDER BY id DESC
            LIMIT ?
        """, (bounded_limit,)).fetchall()
    return [{
        "id": row["id"],
        "generated_at": row["generated_at"],
        "repository": row["repository"],
        "comparison": {"base_branch": row["base_branch"], "target_branch": row["target_branch"]},
        "summary": {
            "total": row["findings_total"],
            "confirmed_errors": row["confirmed_errors"],
            "potential_risks": row["potential_risks"],
            "by_severity": json.loads(row["by_severity_json"]),
        },
        "warnings": json.loads(row["warnings_json"]),
        "findings": json.loads(row["findings_json"]),
    } for row in rows]
