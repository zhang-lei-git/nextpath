"""Authenticated PC workbench for NextPath data operations."""

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
import posixpath
from urllib.parse import quote, unquote, urlsplit

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal


ROOT = Path(__file__).resolve().parent
USER_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
SESSION_COOKIE = "nextpath_ops_session"
INTERNAL_TOOLS = {
    "exam-tracker": "http://127.0.0.1:5001",
    "decision-materials": "http://127.0.0.1:5005",
}
LOGIN_FAILURES = {}


def admin_db_path() -> Path:
    data_dir = Path(os.getenv("NEXT_PATH_ADMIN_DATA_DIR", "/var/lib/nextpath"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "admin-portal.db"


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 210_000)
    return f"{base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_value, digest_value = stored.split("$", 1)
        salt = base64.urlsafe_b64decode(salt_value.encode())
        expected = base64.urlsafe_b64decode(digest_value.encode())
    except (ValueError, UnicodeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 210_000)
    return hmac.compare_digest(actual, expected)


def connection() -> sqlite3.Connection:
    db = sqlite3.connect(admin_db_path())
    db.row_factory = sqlite3.Row
    return db


def initialize_users() -> None:
    username = os.getenv("NEXT_PATH_ADMIN_USERNAME")
    password = os.getenv("NEXT_PATH_ADMIN_PASSWORD")
    if not username or not password:
        raise RuntimeError("必须设置 NEXT_PATH_ADMIN_USERNAME 和 NEXT_PATH_ADMIN_PASSWORD")
    if not USER_PATTERN.fullmatch(username):
        raise RuntimeError("初始管理员用户名只能使用字母、数字、下划线或连字符")
    with connection() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS admin_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )"""
        )
        columns={row[1] for row in db.execute('pragma table_info(admin_users)')}
        if 'is_active' not in columns:
            db.execute('ALTER TABLE admin_users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1')
        if 'role' not in columns:
            db.execute("ALTER TABLE admin_users ADD COLUMN role TEXT NOT NULL DEFAULT 'admin'")
        db.execute('''CREATE TABLE IF NOT EXISTS operation_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, method TEXT NOT NULL,
            path TEXT NOT NULL, status INTEGER NOT NULL, created_at INTEGER NOT NULL)''')
        exists = db.execute("SELECT 1 FROM admin_users LIMIT 1").fetchone()
        if not exists:
            now = int(time.time())
            db.execute(
                "INSERT INTO admin_users (username, password_hash, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (username, password_hash(password), now, now),
            )


def session_secret() -> bytes:
    value = os.getenv("NEXT_PATH_ADMIN_SESSION_SECRET")
    if not value:
        raise RuntimeError("必须设置 NEXT_PATH_ADMIN_SESSION_SECRET")
    return value.encode("utf-8")


def issue_session(username: str) -> str:
    expires_at = int(time.time()) + 12 * 60 * 60
    payload = f"{username}.{expires_at}"
    signature = hmac.new(session_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def csrf_token_for_session(session_token: str | None) -> str:
    """Derive a per-session CSRF token bound to the authenticated session cookie via HMAC."""
    if not session_token:
        return ""
    return hmac.new(
        session_secret(),
        f"csrf:{session_token}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_ops_csrf(request: Request) -> None:
    """Enforce CSRF protection (Sec-Fetch-Site, Origin/Referer host match, and X-CSRF-Token)."""
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site == "cross-site":
        raise HTTPException(status_code=403, detail="跨站请求被拒绝（CSRF 校验失败）")

    expected_host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or ""
    ).split(",")[0].strip().lower()

    origin = (request.headers.get("origin") or "").strip()
    if origin:
        origin_host = urlsplit(origin).netloc.lower()
        if not origin_host or (expected_host and origin_host != expected_host):
            raise HTTPException(status_code=403, detail="请求来源不匹配（CSRF Origin 校验失败）")

    referer = (request.headers.get("referer") or "").strip()
    if referer:
        referer_host = urlsplit(referer).netloc.lower()
        if not referer_host or (expected_host and referer_host != expected_host):
            raise HTTPException(status_code=403, detail="请求引用页不匹配（CSRF Referer 校验失败）")

    session_cookie = request.cookies.get(SESSION_COOKIE)
    expected_token = csrf_token_for_session(session_cookie)
    provided_token = (request.headers.get("x-csrf-token") or "").strip()
    if not expected_token or not provided_token or not hmac.compare_digest(provided_token, expected_token):
        raise HTTPException(status_code=403, detail="缺少或无效的 CSRF 令牌，请刷新页面后重试")


def session_user(token: str | None) -> str | None:
    if not token:
        return None
    try:
        username, expires_at, signature = token.rsplit(".", 2)
        payload = f"{username}.{expires_at}"
        expected = hmac.new(session_secret(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected) or int(expires_at) < int(time.time()):
            return None
    except (ValueError, TypeError):
        return None
    with connection() as db:
        return username if db.execute("SELECT 1 FROM admin_users WHERE username = ? AND is_active=1", (username,)).fetchone() else None


def current_user(request: Request) -> str:
    username = session_user(request.cookies.get(SESSION_COOKIE))
    if not username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录已失效，请重新登录")
    return username


class LoginPayload(BaseModel):
    username: str
    password: str


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_-]{3,32}$")
    password: str = Field(min_length=8, max_length=128)
    role: Literal['admin','collector','reviewer','publisher','analyst','viewer'] = 'collector'


class PasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=128)


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_users()
    yield


app = FastAPI(title="NextPath 数据运营台", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=ROOT / "static"), name="assets")


def operator_role(username):
    with connection() as db:
        row=db.execute('select role from admin_users where username=?',(username,)).fetchone()
    return row['role'] if row else 'viewer'


def require_role(username, roles):
    if operator_role(username) not in {'admin',*roles}:
        raise HTTPException(status_code=403,detail='此账号没有执行该操作的权限')


@app.middleware('http')
async def audit_operations(request: Request, call_next):
    if os.getenv('NEXT_PATH_ADMIN_REQUIRE_HTTPS') == 'true' and request.headers.get('x-forwarded-proto') != 'https' and request.url.scheme != 'https':
        return RedirectResponse('https://nextpath.top/ops'+request.url.path+('?' + request.url.query if request.url.query else ''),status_code=307)
    response=await call_next(request)
    if request.method in {'POST','PUT','PATCH','DELETE'}:
        actor=session_user(request.cookies.get(SESSION_COOKIE)) or 'unauthenticated'
        with connection() as db:
            db.execute('insert into operation_audit (actor,method,path,status,created_at) values (?,?,?,?,?)',
                (actor,request.method,request.url.path[:240],response.status_code,int(time.time())))
    return response


@app.get("/")
async def index(request: Request):
    prefix = '/ops' if request.headers.get('x-forwarded-prefix') == '/ops' else ''
    if not session_user(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse(prefix + '/login', status_code=303)
    content=(ROOT / 'static/index.html').read_text().replace('href="/','href="'+prefix+'/').replace('src="/','src="'+prefix+'/')
    return HTMLResponse(content,headers={'Cache-Control':'private, no-store'})


@app.get("/login")
async def login_page(request: Request):
    prefix = '/ops' if request.headers.get('x-forwarded-prefix') == '/ops' else ''
    if session_user(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse(prefix+'/', status_code=303)
    content=(ROOT / 'static/login.html').read_text().replace('href="/','href="'+prefix+'/').replace('src="/','src="'+prefix+'/')
    return HTMLResponse(content,headers={'Cache-Control':'private, no-store'})


@app.post("/api/auth/login")
async def login(payload: LoginPayload, request: Request) -> JSONResponse:
    key=(request.client.host if request.client else 'unknown',payload.username)
    now=time.time()
    failures=[stamp for stamp in LOGIN_FAILURES.get(key,[]) if stamp>now-600]
    if len(failures)>=10:
        raise HTTPException(status_code=429,detail='登录尝试过多，请稍后再试')
    with connection() as db:
        row = db.execute("SELECT password_hash FROM admin_users WHERE username = ? AND is_active=1", (payload.username,)).fetchone()
    if not row or not verify_password(payload.password, row["password_hash"]):
        LOGIN_FAILURES[key]=[*failures,now]
        raise HTTPException(status_code=401, detail="账号或密码不正确")
    LOGIN_FAILURES.pop(key,None)
    session_tok = issue_session(payload.username)
    csrf_tok = csrf_token_for_session(session_tok)
    response = JSONResponse({"username": payload.username, "csrf_token": csrf_tok})
    response.headers["X-CSRF-Token"] = csrf_tok
    response.set_cookie(SESSION_COOKIE, session_tok, max_age=12 * 60 * 60, httponly=True, samesite="lax",
        secure=request.headers.get('x-forwarded-proto') == 'https' or request.url.scheme == 'https')
    return response


@app.post("/api/auth/logout")
async def logout() -> JSONResponse:
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE)
    return response


@app.get("/api/auth/me")
async def me(request: Request, username: str = Depends(current_user)) -> JSONResponse:
    csrf_tok = csrf_token_for_session(request.cookies.get(SESSION_COOKIE))
    return JSONResponse(
        content={"username": username, "role": operator_role(username), "csrf_token": csrf_tok},
        headers={"Cache-Control": "private, no-store", "X-CSRF-Token": csrf_tok},
    )


@app.get('/api/forecast-scenarios')
async def forecast_scenarios(username: str = Depends(current_user)) -> FileResponse:
    require_role(username, {'analyst'})
    path = admin_db_path().parent / 'forecast-scenarios.json'
    if not path.is_file():
        raise HTTPException(404, '暂无已发布的情景对照')
    return FileResponse(path, media_type='application/json', headers={'Cache-Control': 'private, no-store'})


@app.api_route("/tools/{tool}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@app.api_route("/tools/{tool}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy_internal_tool(tool: str, request: Request, path: str = "", _: str = Depends(current_user)) -> Response:
    """Expose internal legacy tools only through the authenticated operations portal."""
    require_role(_,set())
    upstream = INTERNAL_TOOLS.get(tool)
    if not upstream:
        raise HTTPException(status_code=404, detail="未找到该内部工具")

    target = f"{upstream}/{path}" if path else f"{upstream}/"
    content = await request.body()
    request_headers = {"Accept": request.headers.get("Accept", "*/*")}
    if content and request.headers.get("Content-Type"):
        request_headers["Content-Type"] = request.headers["Content-Type"]

    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            upstream_response = await client.request(
                request.method,
                target,
                params=request.query_params,
                content=content or None,
                headers=request_headers,
            )
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="内部工具暂时无法连接") from error

    body = upstream_response.content
    content_type = upstream_response.headers.get("content-type", "application/octet-stream")
    if tool == "exam-tracker" and path == "" and "text/html" in content_type:
        # The legacy page uses root-relative APIs. Keep those calls inside this authenticated gateway.
        prefix = b'/ops' if request.headers.get('x-forwarded-prefix') == '/ops' else b''
        body = body.replace(b"const API_BASE = '';", b"const API_BASE = '"+prefix+b"/tools/exam-tracker';")

    response_headers = {}
    if "location" in upstream_response.headers:
        location = upstream_response.headers["location"]
        response_headers["Location"] = location if location.startswith("/") else f"/tools/{tool}/"
    return Response(content=body, status_code=upstream_response.status_code, media_type=content_type, headers=response_headers)


@app.get("/api/users")
async def list_users(_: str = Depends(current_user)) -> list[dict]:
    with connection() as db:
        if operator_role(_) != 'admin':
            rows=db.execute('SELECT id,username,role,created_at,updated_at,is_active FROM admin_users WHERE username=?',(_,)).fetchall()
        else:
            rows = db.execute("SELECT id, username, role, created_at, updated_at,is_active FROM admin_users ORDER BY id").fetchall()
    return [dict(row) for row in rows]


@app.post("/api/users", status_code=201)
async def create_user(payload: UserCreate, _: str = Depends(current_user)) -> dict:
    require_role(_,set())
    try:
        with connection() as db:
            now = int(time.time())
            cursor = db.execute(
                "INSERT INTO admin_users (username, password_hash, role, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (payload.username, password_hash(payload.password),payload.role, now, now),
            )
            return {"id": cursor.lastrowid, "username": payload.username, "created_at": now, "updated_at": now}
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="该用户名已存在") from error


class UserUpdate(BaseModel):
    role: Literal['admin','collector','reviewer','publisher','analyst','viewer']
    is_active: bool

@app.patch('/api/users/{user_id}')
async def update_user(user_id: int,payload: UserUpdate,username:str=Depends(current_user)):
    require_role(username,set())
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT * FROM admin_users WHERE id=?',(user_id,)).fetchone()
        if not row:raise HTTPException(404,'用户不存在')
        if row['username']==username and (not payload.is_active or payload.role!='admin'):
            raise HTTPException(409,'不能停用或降级当前管理员')
        db.execute('UPDATE admin_users SET role=?,is_active=?,updated_at=? WHERE id=?',(payload.role,int(payload.is_active),int(time.time()),user_id))
    return {'ok':True}

@app.post("/api/users/{user_id}/password")
async def reset_password(user_id: int, payload: PasswordReset, _: str = Depends(current_user)) -> dict[str, bool]:
    require_role(_,set())
    with connection() as db:
        cursor = db.execute(
            "UPDATE admin_users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (password_hash(payload.password), int(time.time()), user_id),
        )
        if not cursor.rowcount:
            raise HTTPException(status_code=404, detail="未找到用户")
    return {"ok": True}


def sanitize_proxy_path(path: str, request: Request) -> tuple[str, str]:
    """Validate and canonicalize a proxy subpath before RBAC checks and upstream forwarding.

    Rejects any dot segments (`.` / `..`), encoded dot segments (`%2e%2e`, `%252e%252e`),
    encoded slashes (`%2f`), duplicate slashes (`//`), backslashes (`\\` / `%5c`),
    null bytes, or control characters with HTTP 400 so URL normalization can never
    bypass role checks.

    Returns `(canonical_path, encoded_forward_path)`.
    """
    raw_path_bytes = request.scope.get("raw_path")
    if isinstance(raw_path_bytes, (bytes, bytearray)) and raw_path_bytes:
        raw_text = raw_path_bytes.decode("latin-1")
        raw_lower = raw_text.lower()
        if "//" in raw_text or "\\" in raw_text or "%5c" in raw_lower or "%00" in raw_lower:
            raise HTTPException(status_code=400, detail="非法的代理路径")
        for raw_seg in raw_text.split("/"):
            decoded_seg = raw_seg
            for _ in range(3):
                nxt = unquote(decoded_seg)
                if nxt == decoded_seg:
                    break
                decoded_seg = nxt
            if decoded_seg in {".", ".."} or "/" in decoded_seg or "\\" in decoded_seg:
                raise HTTPException(status_code=400, detail="非法的代理路径")

    decoded = path
    for _ in range(3):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt

    if (
        not decoded
        or "\\" in decoded
        or "\x00" in decoded
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded)
        or decoded.startswith("/")
        or decoded.endswith("/")
        or "//" in decoded
    ):
        raise HTTPException(status_code=400, detail="非法的代理路径")

    segments = decoded.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise HTTPException(status_code=400, detail="非法的代理路径")

    canonical = posixpath.normpath(decoded)
    if canonical != decoded or canonical.startswith((".", "/")):
        raise HTTPException(status_code=400, detail="非法的代理路径")

    encoded_forward = "/".join(quote(seg, safe="") for seg in segments)
    return canonical, encoded_forward


@app.get("/api/evidence-calibration/overview")
async def evidence_calibration_overview(request: Request, username: str = Depends(current_user)) -> JSONResponse:
    require_role(username, set())
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        "ops/evidence-calibration/overview",
        request,
    )


@app.get("/api/evidence-calibration/facts/{fact_id}")
async def evidence_calibration_fact_detail(fact_id: str, request: Request, username: str = Depends(current_user)) -> JSONResponse:
    require_role(username, set())
    if not fact_id or fact_id in {".", ".."} or any(ch in fact_id for ch in ("/", "\\", "\x00")):
        raise HTTPException(status_code=400, detail="非法的校准事实标识")
    safe_id = quote(fact_id, safe="")
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        f"ops/evidence-calibration/facts/{safe_id}",
        request,
    )


@app.get("/api/evidence-calibration/gap-radar")
async def evidence_calibration_gap_radar(request: Request, username: str = Depends(current_user)) -> JSONResponse:
    require_role(username, set())
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        "ops/evidence-calibration/gap-radar",
        request,
    )


@app.post("/api/evidence-calibration/social-import/preview")
async def evidence_calibration_social_import_preview(
    request: Request,
    username: str = Depends(current_user),
) -> JSONResponse:
    _, forward_path = sanitize_proxy_path("ops/evidence-calibration/social-import/preview", request)
    require_role(username, set())
    verify_ops_csrf(request)
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        forward_path,
        request,
    )


@app.post("/api/evidence-calibration/social-import/commit")
async def evidence_calibration_social_import_commit(
    request: Request,
    username: str = Depends(current_user),
) -> JSONResponse:
    _, forward_path = sanitize_proxy_path("ops/evidence-calibration/social-import/commit", request)
    require_role(username, set())
    verify_ops_csrf(request)
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        forward_path,
        request,
    )


@app.get("/api/evidence-calibration/release/status")
async def evidence_calibration_release_status(
    request: Request,
    username: str = Depends(current_user),
) -> JSONResponse:
    _, forward_path = sanitize_proxy_path("ops/evidence-calibration/release/status", request)
    require_role(username, set())
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        forward_path,
        request,
    )


@app.post("/api/evidence-calibration/release/preview")
async def evidence_calibration_release_preview(
    request: Request,
    username: str = Depends(current_user),
) -> JSONResponse:
    _, forward_path = sanitize_proxy_path("ops/evidence-calibration/release/preview", request)
    require_role(username, set())
    verify_ops_csrf(request)
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        forward_path,
        request,
    )


@app.post("/api/evidence-calibration/release/publish")
async def evidence_calibration_release_publish(
    request: Request,
    username: str = Depends(current_user),
) -> JSONResponse:
    _, forward_path = sanitize_proxy_path("ops/evidence-calibration/release/publish", request)
    require_role(username, set())
    verify_ops_csrf(request)
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        forward_path,
        request,
    )


@app.post("/api/evidence-calibration/release/rollback")
async def evidence_calibration_release_rollback(
    request: Request,
    username: str = Depends(current_user),
) -> JSONResponse:
    _, forward_path = sanitize_proxy_path("ops/evidence-calibration/release/rollback", request)
    require_role(username, set())
    verify_ops_csrf(request)
    return await proxy_to_nextpath(
        os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"),
        forward_path,
        request,
    )


@app.api_route("/api/data/{path:path}", methods=["GET", "POST", "PATCH", "DELETE"])
async def proxy_data(path: str, request: Request, _: str = Depends(current_user)) -> JSONResponse:
    canonical_path, forward_path = sanitize_proxy_path(path, request)
    if canonical_path == "ops/evidence-calibration" or canonical_path.startswith("ops/evidence-calibration/"):
        require_role(_, set())
        if request.method != "GET":
            verify_ops_csrf(request)
    if request.method != 'GET':
        if canonical_path == 'ops/model-service' or canonical_path.startswith('ops/model-service/'):
            require_role(_, set())
        elif canonical_path == "ops/evidence-calibration" or canonical_path.startswith("ops/evidence-calibration/"):
            require_role(_, set())
        else:
            role='publisher' if canonical_path.startswith('releases') or canonical_path.endswith('/publish') or canonical_path in {'ops/release-apply','ops/release-preview'} else 'reviewer' if canonical_path.endswith('/review') or canonical_path=='ops/batch-review' else 'admin' if canonical_path=='service-pricing' else 'collector'
            require_role(_,{role})
    return await proxy_to_nextpath(os.getenv("NEXT_PATH_API_BASE", "http://127.0.0.1:8000/api/v1/data"), forward_path, request)


@app.api_route("/api/analysis/{path:path}", methods=["GET", "POST", "PUT"])
async def proxy_analysis(path: str, request: Request, _: str = Depends(current_user)) -> JSONResponse:
    canonical_path, forward_path = sanitize_proxy_path(path, request)
    if request.method != 'GET' or canonical_path == 'family-outcomes':require_role(_,{'analyst'})
    return await proxy_to_nextpath(os.getenv("NEXT_PATH_ANALYSIS_API_BASE", "http://127.0.0.1:8000/api/v1/analysis"), forward_path, request)

@app.get('/api/audit')
async def read_audit(_:str=Depends(current_user)):
    require_role(_,set())
    with connection() as db:
        rows=db.execute('select * from operation_audit order by id desc limit 200').fetchall()
    return [dict(row) for row in rows]


async def proxy_to_nextpath(api_base: str, path: str, request: Request) -> JSONResponse:
    api_base = api_base.rstrip("/")
    data_key = os.getenv("DATA_ADMIN_KEY")
    if not data_key:
        raise HTTPException(status_code=503, detail="运营台尚未配置数据管理员密钥")

    content = await request.body()
    async with httpx.AsyncClient(timeout=40) as client:
        try:
            response = await client.request(
                request.method,
                f"{api_base}/{path}",
                params=request.query_params,
                content=content or None,
                headers={"X-Data-Admin-Key": data_key, "X-Data-Actor": session_user(request.cookies.get(SESSION_COOKIE)) or 'unknown', "Content-Type": request.headers.get("Content-Type", "application/json")},
            )
        except httpx.HTTPError as error:
            raise HTTPException(status_code=502, detail=f"无法连接数据服务：{error}") from error

    try:
        if path.endswith('/file') and response.status_code == 200:
            return Response(response.content, media_type=response.headers.get('content-type','application/octet-stream'),
                headers={'Cache-Control':'private, no-store','Content-Disposition':response.headers.get('content-disposition','attachment')})
        payload = response.json()
    except ValueError:
        payload = {"detail": "数据服务返回了无法识别的内容"}
    cache_control = response.headers.get('cache-control')
    if path.startswith('ops/model-service') or path.startswith('ops/evidence-calibration'):
        cache_control = 'private, no-store'
    return JSONResponse(status_code=response.status_code, content=payload,
                        headers={'Cache-Control': cache_control} if cache_control else None)
