"""從 LiteLLM 與 Open WebUI 的資料庫（唯讀）讀資料，統計「人 × 專案 × 模型」。

資料來源：
  * LiteLLM_SpendLogs：每一筆請求的花費、模型、end_user（= 同仁 email）、request_tags
  * LiteLLM_EndUserTable / LiteLLM_BudgetTable：每人預算
  * Open WebUI 的 "group" 表：專案清單（群組名稱 = 專案名稱）

專案規則與 openwebui/functions/project_selector.py 相同，改規則要兩邊一起改。
"""

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg

TZ = ZoneInfo(os.environ.get("TZ") or "Asia/Taipei")
LITELLM_DB_URL = os.environ.get("LITELLM_DB_URL", "")
OPENWEBUI_DB_URL = os.environ.get("OPENWEBUI_DB_URL", "")

UNCLASSIFIED = "內部／未分類"
TAG_PREFIX = "project:"
CLOSED_PREFIX = "[結案]"
NON_PROJECT_PREFIX = "[非專案]"
DEFAULT_PERSON_BUDGET_ID = "ai-hub-default-person"
UNKNOWN_PERSON = "（未知）"

CATEGORIES = ("文字", "圖片", "影片")
STATUS_ACTIVE, STATUS_CLOSED, STATUS_DELETED, STATUS_NONE = "進行中", "結案", "已刪除", "—"


class DataError(Exception):
    """給畫面顯示的中文錯誤。"""


def _connect(url: str) -> psycopg.Connection:
    if not url:
        raise DataError("儀表板沒有設定資料庫連線（LITELLM_DB_URL / OPENWEBUI_DB_URL）。")
    return psycopg.connect(
        url, connect_timeout=5, options="-c default_transaction_read_only=on"
    )


# ---------------------------------------------------------------- 時間
def local_day_bounds_utc(start: date, end: date) -> tuple[datetime, datetime]:
    """把「台灣時間 start 00:00 ～ end 23:59:59」換成資料庫用的 UTC（不含時區）。"""
    start_local = datetime.combine(start, time.min, tzinfo=TZ)
    end_local = datetime.combine(end + timedelta(days=1), time.min, tzinfo=TZ)
    to_utc = lambda d: d.astimezone(timezone.utc).replace(tzinfo=None)  # noqa: E731
    return to_utc(start_local), to_utc(end_local)


def to_local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ)


def today_local() -> date:
    return datetime.now(TZ).date()


# ---------------------------------------------------------------- 標籤解析
def _tags(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return [raw]
    if isinstance(raw, list):
        return [str(t) for t in raw]
    return []


def parse_tags(raw) -> tuple[str | None, str | None]:
    """回傳 (專案名稱或 None, 對話編號或 None)。"""
    project = chat_id = None
    for tag in _tags(raw):
        if tag.startswith(TAG_PREFIX):
            project = tag[len(TAG_PREFIX):].strip() or UNCLASSIFIED
        elif "chat-id" in tag.lower():
            # LiteLLM 依 extra_spend_tag_headers 產生的標籤，格式類似「x-openwebui-chat-id: <編號>」
            value = tag.split(":", 1)[1] if ":" in tag else ""
            chat_id = value.strip() or None
    return project, chat_id


def category_of(call_type: str | None) -> str:
    ct = (call_type or "").lower()
    if "video" in ct:
        return "影片"
    if "image" in ct:
        return "圖片"
    return "文字"


def strip_closed(name: str) -> str:
    return name[len(CLOSED_PREFIX):].strip() if name.startswith(CLOSED_PREFIX) else name


# ---------------------------------------------------------------- 讀資料
@dataclass
class SpendRow:
    when: datetime  # 台灣時間
    spend: float
    model: str
    category: str
    person: str
    project: str


def fetch_rows(start: date, end: date) -> list[SpendRow]:
    lo, hi = local_day_bounds_utc(start, end)
    try:
        with _connect(LITELLM_DB_URL) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT "startTime", spend, model_group, model, call_type, request_tags, end_user
                FROM "LiteLLM_SpendLogs"
                WHERE "startTime" >= %s AND "startTime" < %s
                  AND status IS DISTINCT FROM 'failure'
                ORDER BY "startTime"
                """,
                (lo, hi),
            )
            raw_rows = cur.fetchall()
    except psycopg.errors.InsufficientPrivilege as exc:
        raise DataError(
            "儀表板帳號沒有讀取花費紀錄的權限。請在主機執行 scripts\\grant-dashboard-readonly.ps1。"
        ) from exc
    except psycopg.errors.UndefinedTable as exc:
        raise DataError("LiteLLM 的花費紀錄表還不存在：LiteLLM 是否已經啟動過？") from exc
    except psycopg.OperationalError as exc:
        raise DataError("連不到資料庫，請確認 postgres 服務正在執行。") from exc

    # 第一輪：解析標籤，記下每個對話編號屬於哪個專案
    parsed = []
    chat_projects: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for started, spend, model_group, model, call_type, tags, end_user in raw_rows:
        project, chat_id = parse_tags(tags)
        if project and chat_id:
            chat_projects[chat_id][project] += 1
        parsed.append((started, spend, model_group or model, call_type, end_user, project, chat_id))

    # 第二輪：沒有專案標籤的背景請求（例如自動產生標題），依同一個對話歸回專案
    rows = []
    for started, spend, model, call_type, end_user, project, chat_id in parsed:
        if not project and chat_id in chat_projects:
            counts = chat_projects[chat_id]
            project = max(counts, key=counts.get)
        rows.append(
            SpendRow(
                when=to_local(started),
                spend=float(spend or 0),
                model=model or "（未知模型）",
                category=category_of(call_type),
                person=(end_user or "").strip() or UNKNOWN_PERSON,
                project=project or UNCLASSIFIED,
            )
        )
    return rows


def sum_spend(start: date, end: date) -> float:
    lo, hi = local_day_bounds_utc(start, end)
    with _connect(LITELLM_DB_URL) as conn, conn.cursor() as cur:
        cur.execute(
            'SELECT COALESCE(SUM(spend), 0) FROM "LiteLLM_SpendLogs" '
            'WHERE "startTime" >= %s AND "startTime" < %s '
            "AND status IS DISTINCT FROM 'failure'",
            (lo, hi),
        )
        return float(cur.fetchone()[0] or 0)


def fetch_groups() -> tuple[set[str], set[str], str | None]:
    """回傳 (進行中專案, 結案專案（已去掉前綴）, 錯誤訊息)。讀不到群組時不影響其他畫面。"""
    try:
        with _connect(OPENWEBUI_DB_URL) as conn, conn.cursor() as cur:
            cur.execute('SELECT name FROM "group"')
            names = [str(r[0] or "").strip() for r in cur.fetchall()]
    except Exception:  # noqa: BLE001 - 群組只是輔助資訊
        return set(), set(), "讀不到 Open WebUI 的群組（專案狀態暫時無法顯示）。"
    active, closed = set(), set()
    for name in names:
        if not name or name.startswith(NON_PROJECT_PREFIX):
            continue
        if name.startswith(CLOSED_PREFIX):
            closed.add(strip_closed(name))
        else:
            active.add(name)
    return active, closed, None


def fetch_person_budgets() -> tuple[dict[str, float], float | None]:
    """回傳 (個別設定的每人預算, 預設每人預算)。讀不到就回傳空值。"""
    personal: dict[str, float] = {}
    default = None
    try:
        with _connect(LITELLM_DB_URL) as conn, conn.cursor() as cur:
            cur.execute(
                'SELECT max_budget FROM "LiteLLM_BudgetTable" WHERE budget_id = %s',
                (DEFAULT_PERSON_BUDGET_ID,),
            )
            row = cur.fetchone()
            if row and row[0] is not None:
                default = float(row[0])
            cur.execute(
                """
                SELECT e.user_id, b.max_budget
                FROM "LiteLLM_EndUserTable" e
                JOIN "LiteLLM_BudgetTable" b ON b.budget_id = e.budget_id
                WHERE b.max_budget IS NOT NULL
                """
            )
            for user_id, max_budget in cur.fetchall():
                personal[str(user_id)] = float(max_budget)
    except Exception:  # noqa: BLE001 - 預算只是輔助資訊
        pass
    return personal, default


# ---------------------------------------------------------------- 統計
@dataclass
class Summary:
    start: date
    end: date
    total: float = 0.0
    count: int = 0
    daily: list = field(default_factory=list)
    projects: list = field(default_factory=list)
    people: list = field(default_factory=list)
    categories: dict = field(default_factory=dict)
    models: list = field(default_factory=list)
    unclassified_text_share: float | None = None
    unclassified_total: float = 0.0
    notes: list = field(default_factory=list)


def project_status(name: str, active: set[str], closed: set[str]) -> str:
    if name == UNCLASSIFIED:
        return STATUS_NONE
    if name in active:
        return STATUS_ACTIVE
    if name in closed:
        return STATUS_CLOSED
    return STATUS_DELETED


def summarize(start: date, end: date, alerts: dict[str, float]) -> Summary:
    rows = fetch_rows(start, end)
    active, closed, group_error = fetch_groups()
    personal_budgets, default_budget = fetch_person_budgets()

    s = Summary(start=start, end=end)
    if group_error:
        s.notes.append(group_error)
    s.total = sum(r.spend for r in rows)
    s.count = len(rows)

    # 每日趨勢（沒有花費的日子補 0）
    by_day: dict[date, float] = defaultdict(float)
    for r in rows:
        by_day[r.when.date()] += r.spend
    d = start
    while d <= end:
        s.daily.append({"date": d.isoformat(), "spend": round(by_day.get(d, 0.0), 6)})
        d += timedelta(days=1)

    # 依專案（含進行中但這段期間沒花費的專案）
    proj_spend: dict[str, float] = defaultdict(float)
    proj_count: dict[str, int] = defaultdict(int)
    proj_detail: dict[str, dict[tuple[str, str], list]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
    for r in rows:
        proj_spend[r.project] += r.spend
        proj_count[r.project] += 1
        cell = proj_detail[r.project][(r.person, r.model)]
        cell[0] += r.spend
        cell[1] += 1
    for name in active:
        proj_spend.setdefault(name, 0.0)
    for name, spend in sorted(proj_spend.items(), key=lambda kv: (-kv[1], kv[0])):
        alert = alerts.get(name)
        s.projects.append(
            {
                "name": name,
                "status": project_status(name, active, closed),
                "spend": spend,
                "count": proj_count.get(name, 0),
                "alert": alert,
                "over": alert is not None and spend > alert,
                "detail": [
                    {"person": p, "model": m, "spend": v[0], "count": v[1]}
                    for (p, m), v in sorted(
                        proj_detail[name].items(), key=lambda kv: -kv[1][0]
                    )
                ],
            }
        )

    # 依人（個人預算使用率 = 本月至今花費 ÷ 個人每月預算）
    today = today_local()
    month_start = today.replace(day=1)
    person_spend: dict[str, float] = defaultdict(float)
    person_count: dict[str, int] = defaultdict(int)
    person_month: dict[str, float] = defaultdict(float)
    for r in rows:
        person_spend[r.person] += r.spend
        person_count[r.person] += 1
    if start <= month_start and end >= today:
        month_rows = [r for r in rows if r.when.date() >= month_start]
    else:
        month_rows = fetch_rows(month_start, today)
    for r in month_rows:
        person_month[r.person] += r.spend
    for person, spend in sorted(person_spend.items(), key=lambda kv: (-kv[1], kv[0])):
        budget = personal_budgets.get(person, default_budget)
        mtd = person_month.get(person, 0.0)
        s.people.append(
            {
                "person": person,
                "spend": spend,
                "count": person_count[person],
                "budget": budget,
                "month_spend": mtd,
                "pct": (mtd / budget * 100) if budget else None,
            }
        )

    # 依類別、依模型
    s.categories = {c: 0.0 for c in CATEGORIES}
    model_spend: dict[str, list] = defaultdict(lambda: [0.0, 0, ""])
    for r in rows:
        s.categories[r.category] = s.categories.get(r.category, 0.0) + r.spend
        m = model_spend[r.model]
        m[0] += r.spend
        m[1] += 1
        m[2] = r.category
    s.models = [
        {"model": k, "spend": v[0], "count": v[1], "category": v[2]}
        for k, v in sorted(model_spend.items(), key=lambda kv: -kv[1][0])
    ]

    # 「內部／未分類」佔比：只看文字（圖片／影片本來就可能記不到專案）
    text_total = sum(r.spend for r in rows if r.category == "文字")
    text_unclassified = sum(
        r.spend for r in rows if r.category == "文字" and r.project == UNCLASSIFIED
    )
    s.unclassified_total = sum(r.spend for r in rows if r.project == UNCLASSIFIED)
    s.unclassified_text_share = (text_unclassified / text_total * 100) if text_total else None
    return s


def month_overview(company_budget: float | None) -> dict:
    """本月至今、上月同期、上月全月、佔公司月預算。"""
    today = today_local()
    this_start = today.replace(day=1)
    last_end = this_start - timedelta(days=1)
    last_start = last_end.replace(day=1)
    same_day = min(today.day, last_end.day)
    mtd = sum_spend(this_start, today)
    last_same = sum_spend(last_start, last_start.replace(day=same_day))
    last_full = sum_spend(last_start, last_end)
    change = ((mtd - last_same) / last_same * 100) if last_same else None
    return {
        "month_label": f"{today.year} 年 {today.month} 月",
        "mtd": mtd,
        "last_same": last_same,
        "last_full": last_full,
        "change_pct": change,
        "budget": company_budget,
        "budget_pct": (mtd / company_budget * 100) if company_budget else None,
    }


def export_rows(start: date, end: date) -> list[dict]:
    """CSV 用：依「日期 × 專案 × 同仁 × 模型」彙總。"""
    rows = fetch_rows(start, end)
    active, closed, _ = fetch_groups()
    agg: dict[tuple, list] = defaultdict(lambda: [0.0, 0])
    for r in rows:
        key = (r.when.date().isoformat(), r.project, r.person, r.model, r.category)
        agg[key][0] += r.spend
        agg[key][1] += 1
    out = []
    for (day, project, person, model, category), (spend, count) in sorted(agg.items()):
        out.append(
            {
                "日期": day,
                "專案": project,
                "專案狀態": project_status(project, active, closed),
                "同仁": person,
                "模型": model,
                "類別": category,
                "次數": count,
                "花費（美元，估算）": round(spend, 6),
            }
        )
    return out
