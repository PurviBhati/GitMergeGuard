"""HTTP API: GET /health and POST /analyze.

Uses FastAPI. If FastAPI is not installed, the same two routes are served by
plain Starlette so the service still runs (no /docs page in that case).
Run with: uvicorn mergeguard.api:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request

from . import MergeGuardError, __version__
from .auth_store import (
    ACTIVITY_ANALYSIS,
    ACTIVITY_LOGIN,
    ACTIVITY_LOGOUT,
    ACTIVITY_REGISTERED,
    AuthStoreError,
    authenticate_user,
    create_user,
    list_history,
    log_activity,
    save_analysis,
)
from .engine import analyze
from .gitrepo import GitRepo
from .report import markdown, write_reports

DASHBOARD_DIR = Path(__file__).resolve().parent / "dashboard"
logger = logging.getLogger("mergeguard.api")
SESSION_SECRET = os.environ.get("MERGEGUARD_SESSION_SECRET") or secrets.token_urlsafe(48)
if not os.environ.get("MERGEGUARD_SESSION_SECRET"):
    logger.warning("MERGEGUARD_SESSION_SECRET is not set; sessions will end when the server restarts")


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository_path: str = Field(min_length=1)
    base_branch: str = Field(min_length=1, default="main")
    target_branch: str = Field(min_length=1)
    include_working_tree: bool = False


class FetchBranchesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository_path: str = Field(min_length=1)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=72)


class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=12, max_length=72)


def _check_allowed(path: str) -> None:
    """MERGEGUARD_ALLOWED_ROOTS limits which directories callers may analyze."""
    roots = [r for r in os.environ.get("MERGEGUARD_ALLOWED_ROOTS", "").split(os.pathsep) if r]
    resolved = Path(path).expanduser().resolve()
    if roots and not any(resolved == Path(r).resolve() or Path(r).resolve() in resolved.parents
                         for r in roots):
        raise MergeGuardError("repository_path is outside MERGEGUARD_ALLOWED_ROOTS")


def _session_user(request: Request) -> dict | None:
    user_id = request.session.get("user_id")
    if not isinstance(user_id, int):
        return None
    return {"id": user_id, "name": request.session.get("name", ""),
            "email": request.session.get("email", "")}


def _valid_email(email: str) -> bool:
    return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email.strip()))


def _log_activity_safely(user_id: int, code: int) -> None:
    try:
        log_activity(user_id, code)
    except Exception:
        logger.exception("Could not write activity code %d for user id %d", code, user_id)


def fetch_origin_branches(repository_path: str) -> dict:
    """Explicitly refresh origin's branch refs in a local checkout, then list choices."""
    source = repository_path.strip()
    parsed = urlsplit(source)
    is_windows_path = len(source) >= 3 and source[1] == ":" and source[2] in ("\\", "/")
    if (parsed.scheme and not is_windows_path) or source.startswith("git@"):
        raise MergeGuardError("Fetch branches requires the path to a local Git checkout.")
    _check_allowed(source)
    path = Path(source).expanduser().resolve()
    if not path.is_dir():
        raise MergeGuardError(f"Repository path is not a directory: {path}")

    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https:ssh",
               GIT_OPTIONAL_LOCKS="0")
    command = [
        "git", "-C", str(path),
        "-c", "core.fsmonitor=false",
        "-c", "core.hooksPath=/dev/null",
        "-c", "maintenance.auto=false",
        "-c", "gc.auto=0",
        "-c", "protocol.allow=never",
        "-c", "protocol.https.allow=always",
        "-c", "protocol.ssh.allow=always",
        "fetch", "--no-tags", "--prune", "origin", "+refs/heads/*:refs/remotes/origin/*",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, env=env, timeout=300)
    except FileNotFoundError:
        raise MergeGuardError("git is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        raise MergeGuardError("Fetching origin branches timed out after 5 minutes")
    if result.returncode:
        detail = result.stderr.strip().splitlines()
        message = detail[-1] if detail else "unknown Git error"
        branches = GitRepo(path).branches()
        if any(branch.startswith("origin/") for branch in branches):
            logger.warning("Origin fetch failed; returning cached remote-tracking branches: %s", message)
            return {"branches": branches, "refreshed": False,
                    "warning": f"Origin could not be refreshed ({message}). Showing branches already fetched locally; they may be stale."}
        raise MergeGuardError("Could not fetch origin branches: " + message)

    branches = GitRepo(path).branches()
    logger.info("Fetched origin branches: count=%d", len(branches))
    return {"branches": branches, "refreshed": True, "warning": None}


def run_analysis(request: AnalyzeRequest, user_id: int | None = None) -> dict:
    source = request.repository_path.strip()
    parsed = urlsplit(source)
    is_windows_path = len(source) >= 3 and source[1] == ":" and source[2] in ("\\", "/")
    is_remote = (parsed.scheme != "" and not is_windows_path) or source.startswith("git@")
    logger.info("Analysis requested: source_type=%s base=%s target=%s",
                "remote" if is_remote else "local", request.base_branch, request.target_branch)
    if is_remote:
        if request.include_working_tree:
            raise MergeGuardError("Uncommitted working-tree analysis requires a local Git checkout.")
        if (parsed.scheme != "https" or parsed.hostname not in {"github.com", "www.github.com", "gitlab.com"}
                or parsed.username or parsed.password or parsed.port
                or not parsed.path.strip("/") or parsed.query or parsed.fragment):
            raise MergeGuardError("Use a public HTTPS repository URL from github.com or gitlab.com.")
        with tempfile.TemporaryDirectory(prefix="mergeguard-repo-") as temp_dir:
            checkout = Path(temp_dir) / "repository.git"
            env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https")
            try:
                logger.info("Cloning remote repository host=%s into temporary bare repository", parsed.hostname)
                proc = subprocess.run(
                    ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
                     "-c", "core.hooksPath=/dev/null", "clone", "--bare", "--no-tags",
                     "--no-recurse-submodules", source, str(checkout)],
                    capture_output=True, text=True, env=env, timeout=300,
                )
            except FileNotFoundError:
                raise MergeGuardError("git is not installed or not on PATH")
            except subprocess.TimeoutExpired:
                raise MergeGuardError("Repository clone timed out after 5 minutes")
            if proc.returncode:
                message = proc.stderr.strip().splitlines()
                detail = message[-1] if message else "unknown Git error"
                logger.warning("Repository clone failed: %s", detail)
                raise MergeGuardError(f"Could not clone public repository: {detail}")
            report = analyze(str(checkout), request.base_branch, request.target_branch)
            report["repository"] = source
    else:
        _check_allowed(source)
        report = analyze(source, request.base_branch, request.target_branch,
                         include_working_tree=request.include_working_tree)
    logger.info("Analysis complete: findings=%d warnings=%d changed_files=%d",
                report["summary"]["total"], len(report["warnings"]), len(report["changed_files"]))
    base = os.environ.get("MERGEGUARD_OUTPUT_DIR") or str(Path(tempfile.gettempdir()) / "mergeguard-reports")
    json_path, md_path = write_reports(report, Path(base) / uuid.uuid4().hex)
    history_id = None
    history_warning = None
    if user_id is not None:
        try:
            history_id = save_analysis(user_id, report)
            log_activity(user_id, ACTIVITY_ANALYSIS)
        except Exception as exc:
            history_warning = f"Could not save this analysis to MySQL history: {exc}"
            logger.exception("Could not save analysis history")
    return {**report, "report_markdown": markdown(report),
            "report_files": {"json": str(json_path), "markdown": str(md_path)},
            "history_id": history_id, "history_warning": history_warning}


try:
    from fastapi import FastAPI, HTTPException
    from fastapi.middleware.trustedhost import TrustedHostMiddleware
    from fastapi.responses import FileResponse, JSONResponse
except ImportError:
    from starlette.applications import Starlette
    from starlette.concurrency import run_in_threadpool
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from starlette.requests import Request
    from starlette.responses import FileResponse, JSONResponse
    from starlette.routing import Route

    async def _health(_: Request):
        return JSONResponse({"status": "ok", "version": __version__})

    async def _analyze(request: Request):
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"detail": "Content-Type must be application/json"}, status_code=415)
        try:
            body = AnalyzeRequest.model_validate_json(await request.body())
        except ValidationError as exc:
            return JSONResponse({"detail": json.loads(exc.json())}, status_code=422)
        try:
            user = _session_user(request)
            if not user:
                return JSONResponse({"detail": "Please log in to analyze a repository."}, status_code=401)
            return JSONResponse(await run_in_threadpool(run_analysis, body, user["id"]))
        except MergeGuardError as exc:
            logger.warning("Analysis rejected: %s", exc)
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except Exception:
            logger.exception("Unexpected error while analyzing repository")
            return JSONResponse({"detail": "Analysis failed unexpectedly. Check the MergeGuard server log."},
                                status_code=500)

    async def _branches(request: Request):
        if not _session_user(request):
            return JSONResponse({"detail": "Please log in to fetch branches."}, status_code=401)
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"detail": "Content-Type must be application/json"}, status_code=415)
        try:
            body = FetchBranchesRequest.model_validate_json(await request.body())
        except ValidationError as exc:
            return JSONResponse({"detail": json.loads(exc.json())}, status_code=422)
        try:
            result = await run_in_threadpool(fetch_origin_branches, body.repository_path)
            return JSONResponse(result)
        except MergeGuardError as exc:
            logger.warning("Branch fetch rejected: %s", exc)
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except Exception:
            logger.exception("Unexpected error while fetching origin branches")
            return JSONResponse({"detail": "Branch fetch failed. Check the MergeGuard server log."},
                                status_code=500)

    async def _history(request: Request):
        try:
            user = _session_user(request)
            if not user:
                return JSONResponse({"detail": "Please log in."}, status_code=401)
            return JSONResponse({"items": await run_in_threadpool(list_history, user["id"])})
        except Exception:
            logger.exception("Could not load analysis history")
            return JSONResponse({"detail": "Could not load analysis history. Check the MergeGuard server log."},
                                status_code=500)

    async def _dashboard(request: Request):
        if not _session_user(request):
            from starlette.responses import RedirectResponse
            return RedirectResponse("/login", status_code=303)
        return FileResponse(DASHBOARD_DIR / "index.html", media_type="text/html")

    async def _dashboard_css(_: Request):
        return FileResponse(DASHBOARD_DIR / "styles.css", media_type="text/css")

    async def _dashboard_js(_: Request):
        return FileResponse(DASHBOARD_DIR / "app.js", media_type="text/javascript")

    async def _history_page(request: Request):
        if not _session_user(request):
            from starlette.responses import RedirectResponse
            return RedirectResponse("/login", status_code=303)
        return FileResponse(DASHBOARD_DIR / "history.html", media_type="text/html")

    async def _history_js(_: Request):
        return FileResponse(DASHBOARD_DIR / "history.js", media_type="text/javascript")

    async def _auth_js(_: Request):
        return FileResponse(DASHBOARD_DIR / "auth.js", media_type="text/javascript")

    async def _login_page(request: Request):
        from starlette.responses import RedirectResponse
        if _session_user(request): return RedirectResponse("/", status_code=303)
        return FileResponse(DASHBOARD_DIR / "login.html", media_type="text/html")

    async def _register_page(request: Request):
        from starlette.responses import RedirectResponse
        if _session_user(request): return RedirectResponse("/", status_code=303)
        return FileResponse(DASHBOARD_DIR / "register.html", media_type="text/html")

    async def _me(request: Request):
        user = _session_user(request)
        return JSONResponse({"user": user} if user else {"user": None}, status_code=200 if user else 401)

    async def _logout(request: Request):
        user = _session_user(request)
        if user: await run_in_threadpool(_log_activity_safely, user["id"], ACTIVITY_LOGOUT)
        request.session.clear()
        return JSONResponse({"ok": True})

    async def _auth_post(request: Request, registering: bool):
        try:
            data = await request.json()
            model = RegisterRequest.model_validate(data) if registering else LoginRequest.model_validate(data)
            if not _valid_email(model.email):
                return JSONResponse({"detail": "Enter a valid email address."}, status_code=422)
            if registering and len(model.password.encode("utf-8")) > 72:
                return JSONResponse({"detail": "Password must be 72 UTF-8 bytes or fewer."}, status_code=422)
            if registering:
                user = await run_in_threadpool(create_user, model.name, model.email, model.password)
                code = ACTIVITY_REGISTERED
            else:
                user = await run_in_threadpool(authenticate_user, model.email, model.password)
                if not user:
                    return JSONResponse({"detail": "Email or password is incorrect."}, status_code=401)
                code = ACTIVITY_LOGIN
            request.session.clear()
            request.session.update(user_id=user["id"], name=user["name"], email=user["email"])
            await run_in_threadpool(_log_activity_safely, user["id"], code)
            return JSONResponse({"user": user})
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409 if "already exists" in str(exc) else 422)
        except ValidationError as exc:
            return JSONResponse({"detail": json.loads(exc.json())}, status_code=422)
        except Exception:
            logger.exception("Authentication request failed")
            return JSONResponse({"detail": "Account service is unavailable. Check the database connection and table setup."}, status_code=503)

    async def _auth_login(request: Request): return await _auth_post(request, False)
    async def _auth_register(request: Request): return await _auth_post(request, True)

    app = Starlette(routes=[Route("/health", _health, methods=["GET"]),
                            Route("/analyze", _analyze, methods=["POST"]),
                            Route("/branches", _branches, methods=["POST"]),
                            Route("/api/history", _history, methods=["GET"]),
                            Route("/auth/me", _me, methods=["GET"]),
                            Route("/auth/login", _auth_login, methods=["POST"]),
                            Route("/auth/register", _auth_register, methods=["POST"]),
                            Route("/auth/logout", _logout, methods=["POST"]),
                            Route("/login", _login_page, methods=["GET"]),
                            Route("/register", _register_page, methods=["GET"]),
                            Route("/", _dashboard, methods=["GET"]),
                            Route("/history", _history_page, methods=["GET"]),
                            Route("/dashboard/styles.css", _dashboard_css, methods=["GET"]),
                            Route("/dashboard/app.js", _dashboard_js, methods=["GET"]),
                            Route("/dashboard/history.js", _history_js, methods=["GET"]),
                            Route("/dashboard/auth.js", _auth_js, methods=["GET"])])
    FRAMEWORK = "starlette"
else:
    app = FastAPI(title="MergeGuard", version=__version__)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__}

    @app.post("/analyze")
    def analyze_endpoint(body: AnalyzeRequest, request: Request) -> dict:
        user = _session_user(request)
        if not user: raise HTTPException(status_code=401, detail="Please log in to analyze a repository.")
        try:
            return run_analysis(body, user["id"])
        except MergeGuardError as exc:
            logger.warning("Analysis rejected: %s", exc)
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/branches", include_in_schema=False)
    def branches_endpoint(body: FetchBranchesRequest, request: Request) -> dict:
        if not _session_user(request): raise HTTPException(status_code=401, detail="Please log in to fetch branches.")
        try:
            return fetch_origin_branches(body.repository_path)
        except MergeGuardError as exc:
            logger.warning("Branch fetch rejected: %s", exc)
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/history", include_in_schema=False)
    def history_endpoint(request: Request) -> dict:
        user = _session_user(request)
        if not user: raise HTTPException(status_code=401, detail="Please log in.")
        try:
            return {"items": list_history(user["id"])}
        except Exception as exc:
            logger.exception("Could not load analysis history")
            raise HTTPException(status_code=500, detail="Could not load analysis history") from exc

    @app.exception_handler(Exception)
    async def unexpected_error_handler(_, exc: Exception):
        logger.exception("Unexpected error while handling API request", exc_info=exc)
        return JSONResponse({"detail": "Analysis failed unexpectedly. Check the MergeGuard server log."},
                            status_code=500)

    @app.get("/", include_in_schema=False)
    def dashboard(request: Request):
        if not _session_user(request):
            from fastapi.responses import RedirectResponse
            return RedirectResponse("/login", status_code=303)
        return FileResponse(DASHBOARD_DIR / "index.html", media_type="text/html")

    @app.get("/dashboard/styles.css", include_in_schema=False)
    def dashboard_css() -> FileResponse:
        return FileResponse(DASHBOARD_DIR / "styles.css", media_type="text/css")

    @app.get("/dashboard/app.js", include_in_schema=False)
    def dashboard_js() -> FileResponse:
        return FileResponse(DASHBOARD_DIR / "app.js", media_type="text/javascript")

    @app.get("/history", include_in_schema=False)
    def history_page(request: Request):
        if not _session_user(request):
            from fastapi.responses import RedirectResponse
            return RedirectResponse("/login", status_code=303)
        return FileResponse(DASHBOARD_DIR / "history.html", media_type="text/html")

    @app.get("/login", include_in_schema=False)
    def login_page(request: Request):
        if _session_user(request):
            from fastapi.responses import RedirectResponse
            return RedirectResponse("/", status_code=303)
        return FileResponse(DASHBOARD_DIR / "login.html", media_type="text/html")

    @app.get("/register", include_in_schema=False)
    def register_page(request: Request):
        if _session_user(request):
            from fastapi.responses import RedirectResponse
            return RedirectResponse("/", status_code=303)
        return FileResponse(DASHBOARD_DIR / "register.html", media_type="text/html")

    @app.get("/auth/me", include_in_schema=False)
    def auth_me(request: Request):
        user = _session_user(request)
        if not user: raise HTTPException(status_code=401, detail="Please log in.")
        return {"user": user}

    @app.post("/auth/login", include_in_schema=False)
    def auth_login(body: LoginRequest, request: Request):
        if not _valid_email(body.email): raise HTTPException(status_code=422, detail="Enter a valid email address.")
        try: user = authenticate_user(body.email, body.password)
        except Exception as exc:
            logger.exception("Login database request failed")
            raise HTTPException(status_code=503, detail="Account service is unavailable. Check the database connection.") from exc
        if not user: raise HTTPException(status_code=401, detail="Email or password is incorrect.")
        request.session.clear()
        request.session.update(user_id=user["id"], name=user["name"], email=user["email"])
        _log_activity_safely(user["id"], ACTIVITY_LOGIN)
        return {"user": user}

    @app.post("/auth/register", include_in_schema=False)
    def auth_register(body: RegisterRequest, request: Request):
        if not _valid_email(body.email): raise HTTPException(status_code=422, detail="Enter a valid email address.")
        if len(body.password.encode("utf-8")) > 72: raise HTTPException(status_code=422, detail="Password must be 72 UTF-8 bytes or fewer.")
        try: user = create_user(body.name, body.email, body.password)
        except ValueError as exc: raise HTTPException(status_code=409 if "already exists" in str(exc) else 422, detail=str(exc))
        except Exception as exc:
            logger.exception("Registration database request failed")
            raise HTTPException(status_code=503, detail="Account service is unavailable. Check the database connection and table setup.") from exc
        request.session.clear()
        request.session.update(user_id=user["id"], name=user["name"], email=user["email"])
        _log_activity_safely(user["id"], ACTIVITY_REGISTERED)
        return {"user": user}

    @app.post("/auth/logout", include_in_schema=False)
    def auth_logout(request: Request):
        user = _session_user(request)
        if user: _log_activity_safely(user["id"], ACTIVITY_LOGOUT)
        request.session.clear()
        return {"ok": True}

    @app.get("/dashboard/history.js", include_in_schema=False)
    def history_js() -> FileResponse:
        return FileResponse(DASHBOARD_DIR / "history.js", media_type="text/javascript")

    @app.get("/dashboard/auth.js", include_in_schema=False)
    def auth_js() -> FileResponse:
        return FileResponse(DASHBOARD_DIR / "auth.js", media_type="text/javascript")

    FRAMEWORK = "fastapi"

# Reject unexpected Host headers (protects a localhost server against DNS rebinding).
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET, max_age=43200,
                   same_site="lax", https_only=os.environ.get("MERGEGUARD_COOKIE_HTTPS_ONLY", "false").lower() in {"1", "true", "yes"})
app.add_middleware(TrustedHostMiddleware, allowed_hosts=os.environ.get(
    "MERGEGUARD_ALLOWED_HOSTS", "127.0.0.1,localhost").split(","))
