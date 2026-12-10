"""AI Hub 中文花費儀表板。

給老闆與管理者看：本月花費、每日趨勢、依專案／人／模型的花費、匯出 CSV。
數字是 LiteLLM 依官方價目表算出的估算值，實際金額以 OpenAI、Google 後台帳單為準。
"""

import csv
import io
import logging
import os
import secrets
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import backup_status, data, store

log = logging.getLogger("dashboard")
BASE = Path(__file__).parent
SECRET_KEY = os.environ.get("DASHBOARD_SECRET_KEY") or ""
if len(SECRET_KEY) < 32:
    raise RuntimeError("DASHBOARD_SECRET_KEY 沒有設定或太短，請執行 scripts/init-env.ps1")

app = FastAPI(title="AI Hub 儀表板", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    session_cookie="aihub_dashboard",
    max_age=12 * 60 * 60,
    same_site="lax",
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


# ---------------------------------------------------------------- 顯示格式
def usd(value) -> str:
    if value is None:
        return "—"
    value = float(value)
    if 0 < abs(value) < 0.01:
        return f"${value:,.4f}"
    return f"${value:,.2f}"


def pct(value) -> str:
    return "—" if value is None else f"{value:,.0f}%"


def share(value) -> str:
    """佔比：很小但不是 0 的寫「<1%」，不要顯示成 0%。"""
    if value is None:
        return "—"
    return "<1%" if 0 < value < 1 else f"{value:,.0f}%"


templates.env.filters["usd"] = usd
templates.env.filters["pct"] = pct
templates.env.filters["share"] = share


@app.on_event("startup")
def _startup() -> None:
    store.init()


# ---------------------------------------------------------------- 登入與權限
_failed: dict[str, list[float]] = {}
_LOCK_AFTER, _LOCK_SECONDS = 5, 300


def _locked(key: str) -> bool:
    now = time.time()
    attempts = [t for t in _failed.get(key, []) if now - t < _LOCK_SECONDS]
    _failed[key] = attempts
    return len(attempts) >= _LOCK_AFTER


def current_user(request: Request) -> dict | None:
    user = request.session.get("user")
    if not user:
        return None
    # 帳號被刪除或改了角色，立即生效
    fresh = store.get_user(user.get("username", ""))
    if not fresh:
        request.session.clear()
        return None
    return {"username": fresh["username"], "role": fresh["role"]}


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def csrf_ok(request: Request, token: str) -> bool:
    expected = request.session.get("csrf") or ""
    return bool(expected) and secrets.compare_digest(expected, token or "")


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.setdefault("user", current_user(request))
    ctx["csrf"] = csrf_token(request)
    ctx["roles"] = store.ROLES
    return templates.TemplateResponse(request, name, ctx)


def to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


@app.get("/healthz", response_class=PlainTextResponse)
def healthz() -> str:
    return "ok"


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if current_user(request):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", user=None, error=None, no_users=not store.list_users())


@app.post("/login")
def login(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    csrf: str = Form(""),
):
    if not csrf_ok(request, csrf):
        return to_login()
    client = request.client.host if request.client else "?"
    key = f"{client}|{username.strip().lower()}"
    if _locked(key):
        return render(request, "login.html", user=None, no_users=False,
                      error="嘗試太多次，請 5 分鐘後再試。")
    user = store.authenticate(username.strip(), password)
    if not user:
        _failed.setdefault(key, []).append(time.time())
        return render(request, "login.html", user=None, no_users=False,
                      error="帳號或密碼錯誤。")
    _failed.pop(key, None)
    request.session.clear()
    request.session["user"] = user
    return RedirectResponse("/", status_code=303)


@app.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    if csrf_ok(request, csrf):
        request.session.clear()
    return to_login()


# ---------------------------------------------------------------- 主畫面
def parse_range(start: str | None, end: str | None) -> tuple[date, date]:
    today = data.today_local()
    try:
        s = date.fromisoformat(start) if start else today.replace(day=1)
    except ValueError:
        s = today.replace(day=1)
    try:
        e = date.fromisoformat(end) if end else today
    except ValueError:
        e = today
    if e < s:
        s, e = e, s
    if (e - s).days > 731:  # 最多兩年，避免一次讀太多
        s = e - timedelta(days=731)
    return s, e


def quick_ranges() -> list[dict]:
    today = data.today_local()
    this_start = today.replace(day=1)
    last_end = this_start - timedelta(days=1)
    ranges = [
        {"label": "本月", "start": this_start, "end": today},
        {"label": "上月", "start": last_end.replace(day=1), "end": last_end},
        {"label": "近 7 天", "start": today - timedelta(days=6), "end": today},
        {"label": "今年", "start": today.replace(month=1, day=1), "end": today},
    ]
    # 按鈕上直接寫日期（「近 30 天」2026-12-10 依管理者要求拿掉，和「本月」容易搞混）
    for r in ranges:
        r["dates"] = f"{r['start'].month}/{r['start'].day}–{r['end'].month}/{r['end'].day}"
    return ranges


def parse_filters(project: str | None, sort: str | None) -> tuple[str | None, str]:
    project = (project or "").strip()[:200] or None
    sort = sort if sort in data.SORTS else data.DEFAULT_SORT
    return project, sort


def filter_query(project: str | None, sort: str) -> str:
    """接在期間連結後面，切換期間時保留專案篩選與排序。"""
    params = {}
    if project:
        params["project"] = project
    if sort != data.DEFAULT_SORT:
        params["sort"] = sort
    return ("&" + urlencode(params)) if params else ""


@app.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    start: str | None = None,
    end: str | None = None,
    project: str | None = None,
    sort: str | None = None,
):
    user = current_user(request)
    if not user:
        return to_login()
    s, e = parse_range(start, end)
    project, sort = parse_filters(project, sort)
    error, summary, overview = None, None, None
    try:
        overview = data.month_overview(store.get_company_budget())
        summary = data.summarize(
            s, e, store.get_project_alerts(), store.get_person_alert(), project=project, sort=sort,
            hidden_people=frozenset(store.get_hidden_people()),
        )
    except data.DataError as exc:
        error = str(exc)
    except Exception:  # noqa: BLE001
        log.exception("讀取儀表板資料失敗")
        error = "讀取資料時發生錯誤，請稍後再試；若持續發生，請管理者查看儀表板記錄（docker compose logs dashboard）。"
    return render(
        request,
        "index.html",
        user=user,
        start=s,
        end=e,
        ranges=quick_ranges(),
        project=project,
        sort=sort,
        sorts=data.SORTS,
        keep=filter_query(project, sort),
        summary=summary,
        overview=overview,
        error=error,
        unclassified=data.UNCLASSIFIED,
        backup_notices=backup_status.notices() if user["role"] == "admin" else [],
    )


def _csv_safe(value):
    # 避免 Excel 把開頭是 = + - @ 的文字當成公式
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


@app.get("/export.csv")
def export_csv(
    request: Request, start: str | None = None, end: str | None = None, project: str | None = None
):
    if not current_user(request):
        return to_login()
    s, e = parse_range(start, end)
    project, _ = parse_filters(project, None)
    try:
        rows = data.export_rows(s, e, project)
    except data.DataError as exc:
        return PlainTextResponse(str(exc), status_code=503)
    buf = io.StringIO()
    headers = ["日期", "專案", "專案狀態", "同仁", "模型", "類別", "次數", "花費（美元，估算）"]
    writer = csv.DictWriter(buf, fieldnames=headers)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _csv_safe(v) for k, v in row.items()})
    body = "﻿" + buf.getvalue()  # 加 BOM，Excel 打開中文才不會亂碼
    filename = f"ai-hub-spend_{s.isoformat()}_{e.isoformat()}.csv"
    disposition = f'attachment; filename="{filename}"'
    if project:  # 中文檔名放 filename*（標頭本身只能用 ASCII）
        utf8_name = f"ai-hub-spend_{project}_{s.isoformat()}_{e.isoformat()}.csv"
        disposition += f"; filename*=UTF-8''{quote(utf8_name)}"
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": disposition},
    )


# ---------------------------------------------------------------- 我的帳號
@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request):
    user = current_user(request)
    if not user:
        return to_login()
    return render(request, "account.html", user=user, message=None, error=None)


@app.post("/account/password", response_class=HTMLResponse)
def change_password(
    request: Request,
    current: str = Form(""),
    new: str = Form(""),
    confirm: str = Form(""),
    csrf: str = Form(""),
):
    user = current_user(request)
    if not user:
        return to_login()
    error = None
    if not csrf_ok(request, csrf):
        error = "頁面已過期，請重新整理後再試。"
    elif not store.authenticate(user["username"], current):
        error = "目前密碼不正確。"
    elif new != confirm:
        error = "兩次輸入的新密碼不一樣。"
    else:
        error = store.password_problem(new)
    if error:
        return render(request, "account.html", user=user, message=None, error=error)
    store.set_password(user["username"], new)
    return render(request, "account.html", user=user, message="密碼已更新。", error=None)


# ---------------------------------------------------------------- 設定（管理者）
def _settings_context(request: Request, user: dict, message=None, error=None) -> dict:
    alerts = store.get_project_alerts()
    active, closed, group_error = data.fetch_groups()
    projects = sorted(set(active) | set(alerts))
    return {
        "user": user,
        "company_budget": store.get_company_budget(),
        "person_alert": store.get_person_alert(),
        "hidden_people": "\n".join(store.get_hidden_people()),
        "projects": [{"name": p, "alert": alerts.get(p),
                      "status": data.project_status(p, active, closed)} for p in projects],
        "users": store.list_users(),
        "group_error": group_error,
        "message": message,
        "error": error,
    }


def _require_admin(request: Request):
    user = current_user(request)
    if not user:
        return None, to_login()
    if user["role"] != "admin":
        return None, RedirectResponse("/", status_code=303)
    return user, None


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect
    return render(request, "settings.html", **_settings_context(request, user))


def _parse_amount(raw: str) -> float | None:
    raw = (raw or "").strip().replace(",", "").replace("$", "")
    if not raw:
        return None
    value = float(raw)
    if value < 0:
        raise ValueError
    return value


@app.post("/settings/budget", response_class=HTMLResponse)
def save_budget(
    request: Request,
    company_budget: str = Form(""),
    person_alert: str = Form(""),
    csrf: str = Form(""),
):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect
    if not csrf_ok(request, csrf):
        return render(request, "settings.html", **_settings_context(request, user, error="頁面已過期，請重新整理後再試。"))
    try:
        company = _parse_amount(company_budget)
        person = _parse_amount(person_alert)
    except ValueError:
        return render(request, "settings.html", **_settings_context(request, user, error="金額格式不正確。"))
    store.set_setting("company_monthly_budget", "" if company is None else str(company))
    store.set_setting("person_monthly_alert", "" if person is None else str(person))
    return render(request, "settings.html", **_settings_context(request, user, message="金額已儲存。"))


@app.post("/settings/hidden", response_class=HTMLResponse)
def save_hidden(request: Request, hidden_people: str = Form(""), csrf: str = Form("")):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect
    if not csrf_ok(request, csrf):
        return render(request, "settings.html", **_settings_context(request, user, error="頁面已過期，請重新整理後再試。"))
    store.set_hidden_people(hidden_people.replace(",", "\n").splitlines())
    return render(request, "settings.html", **_settings_context(request, user, message="不列出的帳號已儲存。"))


@app.post("/settings/alerts", response_class=HTMLResponse)
def save_alerts(
    request: Request,
    project: list[str] = Form([]),
    amount: list[str] = Form([]),
    new_project: str = Form(""),
    new_amount: str = Form(""),
    csrf: str = Form(""),
):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect
    if not csrf_ok(request, csrf):
        return render(request, "settings.html", **_settings_context(request, user, error="頁面已過期，請重新整理後再試。"))
    updates: dict[str, float | None] = {}
    try:
        for name, raw in zip(project, amount):
            updates[name] = _parse_amount(raw)
        if new_project.strip():
            updates[new_project.strip()] = _parse_amount(new_amount)
    except ValueError:
        return render(request, "settings.html", **_settings_context(request, user, error="金額格式不正確。"))
    store.save_project_alerts(updates)
    return render(request, "settings.html", **_settings_context(request, user, message="專案提醒金額已儲存。"))


@app.post("/settings/users", response_class=HTMLResponse)
def manage_users(
    request: Request,
    action: str = Form(""),
    username: str = Form(""),
    password: str = Form(""),
    role: str = Form("viewer"),
    csrf: str = Form(""),
):
    user, redirect = _require_admin(request)
    if redirect:
        return redirect
    ctx = lambda **kw: _settings_context(request, user, **kw)  # noqa: E731
    if not csrf_ok(request, csrf):
        return render(request, "settings.html", **ctx(error="頁面已過期，請重新整理後再試。"))
    username = username.strip()
    if not username:
        return render(request, "settings.html", **ctx(error="請填帳號名稱。"))

    if action in ("add", "reset"):
        problem = store.password_problem(password)
        if problem:
            return render(request, "settings.html", **ctx(error=problem))
        if action == "add":
            if role not in store.ROLES:
                return render(request, "settings.html", **ctx(error="角色不正確。"))
            existing = store.get_user(username)
            if existing:
                return render(request, "settings.html", **ctx(error="這個帳號已經存在；要改密碼請用「重設密碼」。"))
            store.upsert_user(username, password, role)
            return render(request, "settings.html", **ctx(message=f"已新增帳號 {username}。"))
        if not store.get_user(username):
            return render(request, "settings.html", **ctx(error="找不到這個帳號。"))
        store.set_password(username, password)
        return render(request, "settings.html", **ctx(message=f"已重設 {username} 的密碼。"))

    if action == "delete":
        target = store.get_user(username)
        if not target:
            return render(request, "settings.html", **ctx(error="找不到這個帳號。"))
        if username == user["username"]:
            return render(request, "settings.html", **ctx(error="不能刪除自己正在使用的帳號。"))
        if target["role"] == "admin" and store.count_admins() <= 1:
            return render(request, "settings.html", **ctx(error="至少要保留一個管理者帳號。"))
        store.delete_user(username)
        return render(request, "settings.html", **ctx(message=f"已刪除帳號 {username}。"))

    return render(request, "settings.html", **ctx(error="不明的操作。"))
