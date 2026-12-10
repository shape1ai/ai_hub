"""儀表板自己的小資料庫（SQLite）：登入帳號、公司預算、每人與專案的提醒金額（只標紅，不擋）。

花費資料不存在這裡，一律即時從 LiteLLM 的資料庫唯讀讀取。
"""

import hashlib
import hmac
import os
import secrets
import sqlite3
from contextlib import closing

from . import data

DATA_DIR = os.environ.get("DASHBOARD_DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "dashboard.sqlite")

ROLES = {"admin": "管理者", "viewer": "檢視者"}
_ITERATIONS = 240_000


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with closing(_connect()) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                username   TEXT PRIMARY KEY,
                pw_hash    TEXT NOT NULL,
                role       TEXT NOT NULL CHECK (role IN ('admin', 'viewer')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS project_alerts (
                project TEXT PRIMARY KEY,
                amount  REAL NOT NULL
            );
            """
        )


# ---------------------------------------------------------------- 密碼
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def password_problem(password: str) -> str | None:
    """和 Open WebUI 相同的規則：至少 8 碼、含 1 個數字與 1 個小寫英文字母。"""
    if len(password) < 8:
        return "密碼至少 8 碼"
    if not any(c.isdigit() for c in password):
        return "密碼要包含至少 1 個數字"
    if not any("a" <= c <= "z" for c in password):
        return "密碼要包含至少 1 個小寫英文字母"
    return None


# ---------------------------------------------------------------- 帳號
def list_users() -> list[dict]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT username, role, created_at FROM users ORDER BY username"
        ).fetchall()
    return [dict(r) for r in rows]


def get_user(username: str) -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT username, pw_hash, role FROM users WHERE username = ?", (username,)
        ).fetchone()
    return dict(row) if row else None


def authenticate(username: str, password: str) -> dict | None:
    user = get_user(username)
    if user and verify_password(password, user["pw_hash"]):
        return {"username": user["username"], "role": user["role"]}
    # 帳號不存在時也做一次雜湊，避免從回應時間猜帳號
    if not user:
        verify_password(password, hash_password("timing-equalizer-0"))
    return None


def upsert_user(username: str, password: str, role: str) -> None:
    if role not in ROLES:
        raise ValueError("role 只能是 admin 或 viewer")
    with closing(_connect()) as conn, conn:
        conn.execute(
            """
            INSERT INTO users (username, pw_hash, role) VALUES (?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET pw_hash = excluded.pw_hash, role = excluded.role
            """,
            (username, hash_password(password), role),
        )


def set_password(username: str, password: str) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute(
            "UPDATE users SET pw_hash = ? WHERE username = ?",
            (hash_password(password), username),
        )


def delete_user(username: str) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute("DELETE FROM users WHERE username = ?", (username,))


def count_admins() -> int:
    with closing(_connect()) as conn:
        return conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0]


# ---------------------------------------------------------------- 設定
def get_setting(key: str, default: str | None = None) -> str | None:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def _get_amount(key: str) -> float | None:
    raw = get_setting(key)
    try:
        return float(raw) if raw not in (None, "") else None
    except ValueError:
        return None


def get_company_budget() -> float | None:
    return _get_amount("company_monthly_budget")


def get_person_alert() -> float | None:
    """每人每月提醒金額：本月至今花費超過就標紅（不擋）。"""
    return _get_amount("person_monthly_alert")


def get_project_alerts() -> dict[str, float]:
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT project, amount FROM project_alerts").fetchall()
    return {r["project"]: r["amount"] for r in rows}


def save_project_alerts(alerts: dict[str, float | None]) -> None:
    with closing(_connect()) as conn, conn:
        for project, amount in alerts.items():
            if amount is None:
                conn.execute("DELETE FROM project_alerts WHERE project = ?", (project,))
            else:
                conn.execute(
                    "INSERT INTO project_alerts (project, amount) VALUES (?, ?) "
                    "ON CONFLICT(project) DO UPDATE SET amount = excluded.amount",
                    (project, amount),
                )


def get_hidden_people() -> list[str]:
    """「依人」不列的帳號（一行一個）。從沒設定過時用 data.HIDDEN_PEOPLE_DEFAULT。"""
    raw = get_setting("hidden_people")
    if raw is None:
        return list(data.HIDDEN_PEOPLE_DEFAULT)
    return [line.strip() for line in raw.splitlines() if line.strip()]


def set_hidden_people(people: list[str]) -> None:
    seen = []
    for p in people:
        p = p.strip()
        if p and p not in seen:
            seen.append(p)
    set_setting("hidden_people", "\n".join(seen))
