"""MySQL access for MergeGuard accounts, activity events, and saved reports."""
from __future__ import annotations

import json
import os
import time
from typing import Any

import bcrypt
import pymysql
from pymysql.cursors import DictCursor


class AuthStoreError(RuntimeError):
    pass


ACTIVITY_REGISTERED = 1
ACTIVITY_LOGIN = 2
ACTIVITY_LOGOUT = 3
ACTIVITY_ANALYSIS = 4


def _connect():
    try:
        return pymysql.connect(
            host=os.environ.get("MERGEGUARD_DB_HOST", "127.0.0.1"),
            port=int(os.environ.get("MERGEGUARD_DB_PORT", "3306")),
            user=os.environ.get("MERGEGUARD_DB_USER", "root"),
            password=os.environ.get("MERGEGUARD_DB_PASSWORD", ""),
            database=os.environ.get("MERGEGUARD_DB_NAME", "gitmergeguard"),
            charset="utf8mb4",
            cursorclass=DictCursor,
            connect_timeout=5,
            read_timeout=10,
            write_timeout=10,
            autocommit=False,
        )
    except (pymysql.MySQLError, ValueError) as exc:
        raise AuthStoreError("Could not connect to the configured MergeGuard database.") from exc


def _hash_password(password: str) -> str:
    encoded = password.encode("utf-8")
    if len(encoded) > 72:
        raise ValueError("Password must be 72 UTF-8 bytes or fewer.")
    return bcrypt.hashpw(encoded, bcrypt.gensalt(rounds=12)).decode("ascii")


def _verify_password(password: str, stored: str) -> bool:
    try:
        encoded = password.encode("utf-8")
        if len(encoded) > 72:
            return False
        value = stored.encode("ascii")
        if value.startswith(b"$2y$"):
            value = b"$2b$" + value[4:]
        return bcrypt.checkpw(encoded, value)
    except (ValueError, TypeError, UnicodeError):
        return False


def create_user(name: str, email: str, password: str) -> dict:
    normalized_email = email.strip().lower()
    hashed_password = _hash_password(password)
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id FROM `user` WHERE LOWER(email)=%s AND deleted_at IS NULL LIMIT 1",
                           (normalized_email,))
            if cursor.fetchone():
                raise ValueError("An account with that email already exists.")
            cursor.execute(
                "INSERT INTO `user` (name, pswd, email, created_at, updated_at, deleted_at) "
                "VALUES (%s, %s, %s, CURRENT_TIMESTAMP, NULL, NULL)",
                (name.strip(), hashed_password, normalized_email),
            )
            user_id = cursor.lastrowid
        connection.commit()
        return {"id": int(user_id), "name": name.strip(), "email": normalized_email}
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def authenticate_user(email: str, password: str) -> dict | None:
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, name, email, pswd FROM `user` WHERE LOWER(email)=%s AND deleted_at IS NULL LIMIT 1",
                (email.strip().lower(),),
            )
            row = cursor.fetchone()
        if not row or not _verify_password(password, row["pswd"]):
            return None
        return {"id": int(row["id"]), "name": row["name"], "email": row["email"]}
    finally:
        connection.close()


def log_activity(user_id: int, code: int) -> None:
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO activity_log (user_id, desrciption, created_at, updated_at, deleted_at) "
                "VALUES (%s, %s, CURRENT_TIMESTAMP, NULL, NULL)",
                (user_id, code),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def save_analysis(user_id: int, report: dict) -> int:
    comparison = report["comparison"]
    summary = report["summary"]
    stored_report: dict[str, Any] = {
        "repository": report["repository"],
        "comparison": comparison,
        "summary": summary,
        "warnings": report.get("warnings", []),
        "findings": [{key: finding.get(key) for key in (
            "rule_id", "severity", "title", "kind", "changed", "affected",
            "explanation", "suggested_fix", "confidence",
        )} for finding in report.get("findings", [])],
    }
    severity_order = {"info": 1, "low": 2, "medium": 3, "high": 4, "critical": 5}
    highest_severity = max(
        (severity_order.get(finding.get("severity"), 0) for finding in report.get("findings", [])),
        default=0,
    )
    now = int(time.time())
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO history "
                "(user_id, project, module, error_type, description, model, created_at, updated_at, deleted_at, report_json) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0, %s)",
                (
                    user_id,
                    str(report["repository"])[:255],
                    f"{comparison['base_branch']} -> {comparison['target_branch']}"[:255],
                    highest_severity,
                    int(summary["total"]),
                    "MergeGuard",
                    now,
                    now,
                    json.dumps(stored_report, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            history_id = cursor.lastrowid
        connection.commit()
        return int(history_id)
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def list_history(user_id: int, limit: int = 100) -> list[dict]:
    bounded_limit = min(max(int(limit), 1), 500)
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, project, module, error_type, description, created_at, report_json "
                "FROM history WHERE user_id=%s AND deleted_at=0 ORDER BY id DESC LIMIT %s",
                (user_id, bounded_limit),
            )
            rows = cursor.fetchall()
        results = []
        for row in rows:
            raw = row["report_json"]
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            payload = json.loads(raw) if raw else {}
            comparison = payload.get("comparison") or {}
            if not comparison:
                base, separator, target = str(row["module"]).partition(" -> ")
                comparison = {"base_branch": base, "target_branch": target if separator else ""}
            summary = payload.get("summary") or {
                "total": int(row["description"] or 0), "confirmed_errors": 0,
                "potential_risks": int(row["description"] or 0),
                "by_severity": {"critical": 0, "high": 0},
            }
            results.append({
                "id": row["id"],
                "project": row["project"],
                "repository": payload.get("repository", row["project"]),
                "module": row["module"],
                "error_type": row["error_type"],
                "description": row["description"],
                "created_at": row["created_at"],
                "generated_at": int(row["created_at"]) * 1000,
                "comparison": comparison,
                "summary": summary,
                "warnings": payload.get("warnings", []),
                "findings": payload.get("findings", []),
                **payload,
            })
        return results
    finally:
        connection.close()
