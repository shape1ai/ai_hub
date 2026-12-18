"""從 LiteLLM 與 Open WebUI 的資料庫（唯讀）讀資料，統計「人 × 專案 × 模型」。

資料來源：
  * LiteLLM_SpendLogs：每一筆請求的花費、模型、end_user（= 同仁 email）、request_tags
  * Open WebUI 的 "group" 表：專案清單（群組名稱 = 專案名稱）
  * 提醒金額（每人每月、各專案累計）存在儀表板自己的設定（store.py），只標紅、不擋。

專案規則與 openwebui/functions/project_selector.py 相同，改規則要兩邊一起改。
"""

import json
import os
import re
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
UNKNOWN_PERSON = "（未知）"
DELETED_LABEL = "已刪除的專案"  # 已刪除專案不列名稱；花費要加總的地方（分段長條）併成這一段灰色
# 「依人」預設不列的帳號（管理者可在設定頁改；花費仍算進合計）
HIDDEN_PEOPLE_DEFAULT = ("model-test@ai-hub.local", UNKNOWN_PERSON)
MEDIA_MATCH_SECONDS = 120  # 沒標籤的圖片／影片，找同一人前後 2 分鐘內有專案標籤的請求
HISTORY_START = date(2026, 1, 1)  # 平台啟用前沒有資料；專案累計從這天算起

CATEGORIES = ("文字", "圖片", "影片")
STATUS_ACTIVE, STATUS_CLOSED, STATUS_DELETED, STATUS_NONE = "進行中", "結案", "已刪除", "—"


_GPT_ID = re.compile(r"^gpt-(\d+(?:\.\d+)*)-([a-z]+)$")


def model_label(model: str) -> str:
    """模型代號 → 官方名稱（gpt-6.2-sol → GPT-6.2 Sol）；其他（圖片、Gemini）照原名。

    花費紀錄只有底層模型，看不出推理等級（輕度／中／高都算在同一個模型）。
    """
    model = model or ""
    m = _GPT_ID.match(model)
    if m:
        return f"GPT-{m.group(1)} {m.group(2).capitalize()}"
    if model.startswith("text-embedding"):
        return "知識庫索引"  # 上傳檔案、知識庫建立搜尋索引
    if model == "gpt-image-edit":
        return "圖片：改圖"
    if model == "gemini-omni-video":
        return "影片：Gemini Omni"  # 影片工具（openwebui/tools/video_tools.py）
    if "(" in model and "$" in model:  # 生圖預設，例如「自動(依描述)$0.035-0.045」
        return "圖片：" + model.split("(", 1)[0]
    return model or "（未知模型）"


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


def category_of(call_type: str | None, model: str | None = None) -> str:
    ct = (call_type or "").lower()
    # 影片工具走 Gemini Interactions API（call_type＝acreate_interaction），只能從模型名稱看出是影片
    if "video" in ct or "video" in (model or "").lower():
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

    # 每個人「有專案標籤」的請求時間，給下面的圖片／影片配對用
    tagged_by_person: dict[str, list] = defaultdict(list)
    for started, _s, _m, _c, end_user, project, _chat in parsed:
        if project and end_user:
            tagged_by_person[end_user].append((started, project))

    # 第二輪：補上沒有專案標籤的請求
    #  1. 背景請求（例如自動產生標題）：依同一個對話編號歸回專案
    #  2. 圖片／影片：模型在對話中自己呼叫生圖工具時，Open WebUI 不會帶對話編號，
    #     改用「同一個人、前後 2 分鐘內最接近的一筆有專案標籤的請求」歸回專案
    #     （生圖一定發生在一輪對話中間，那一輪的文字請求帶有專案標籤）
    rows = []
    for started, spend, model, call_type, end_user, project, chat_id in parsed:
        if not project and chat_id in chat_projects:
            counts = chat_projects[chat_id]
            project = max(counts, key=counts.get)
        if not project and end_user and category_of(call_type, model) != "文字":
            nearby = [
                (abs((t - started).total_seconds()), p)
                for t, p in tagged_by_person.get(end_user, [])
                if abs((t - started).total_seconds()) <= MEDIA_MATCH_SECONDS
            ]
            if nearby:
                project = min(nearby)[1]
        rows.append(
            SpendRow(
                when=to_local(started),
                spend=float(spend or 0),
                model=model or "（未知模型）",
                category=category_of(call_type, model),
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


# ---------------------------------------------------------------- 統計
@dataclass
class Summary:
    start: date
    end: date
    total: float = 0.0
    count: int = 0
    projects: list = field(default_factory=list)
    people: list = field(default_factory=list)
    categories: dict = field(default_factory=dict)
    models: list = field(default_factory=list)
    unclassified_text_share: float | None = None
    unclassified_total: float = 0.0
    notes: list = field(default_factory=list)
    project: str | None = None  # 只看這個專案；None＝全部
    sort: str = "spend"
    project_options: list = field(default_factory=list)


def project_status(name: str, active: set[str], closed: set[str]) -> str:
    if name == UNCLASSIFIED:
        return STATUS_NONE
    if name in active:
        return STATUS_ACTIVE
    if name in closed:
        return STATUS_CLOSED
    return STATUS_DELETED


SORTS = {"spend": "花費（高→低）", "count": "次數（多→少）", "name": "名稱"}
DEFAULT_SORT = "spend"


def _sort_key(sort: str, name_field: str):
    if sort == "count":
        return lambda x: (-x["count"], -x["spend"], x[name_field])
    if sort == "name":
        return lambda x: (x[name_field] == UNCLASSIFIED, x[name_field])
    return lambda x: (-x["spend"], x[name_field])


def _share(part: float, whole: float) -> float:
    return (part / whole * 100) if whole else 0.0


SEGMENT_SLOTS = 8  # 依專案的分段長條最多 8 種顏色（static/style.css 的 --p1～--p8）


def short_person(person: str) -> str:
    return person.split("@", 1)[0] if "@" in person else person


def _person_segments(people: list, project_spend: float) -> list:
    """依專案的分段長條：專案裡每位同仁一段，依花費由大到小。

    顏色依「這個專案裡、這段期間」花費名次固定給（不受排序選項、專案篩選影響）；
    超過 8 人時前 7 人各一色，其餘合成灰色「其他 N 人」（不產生第 9 種顏色）。
    同時把顏色編號寫回 people 的 slot，明細表用同一個色塊。
    """
    ranked = sorted((p for p in people if p["spend"] > 0), key=lambda p: (-p["spend"], p["person"]))
    named = ranked if len(ranked) <= SEGMENT_SLOTS else ranked[: SEGMENT_SLOTS - 1]
    segments = []
    for i, p in enumerate(named, start=1):
        p["slot"] = i
        segments.append(
            {"slot": i, "label": p["person"], "short": short_person(p["person"]),
             "spend": p["spend"], "share": _share(p["spend"], project_spend)}
        )
    rest = ranked[len(named):]
    if rest:
        rest_spend = sum(p["spend"] for p in rest)
        for p in rest:
            p["slot"] = 0
        segments.append(
            {"slot": 0, "label": "、".join(p["person"] for p in rest),
             "short": f"其他 {len(rest)} 人", "spend": rest_spend,
             "share": _share(rest_spend, project_spend)}
        )
    for p in people:
        p.setdefault("slot", 0)
    return segments


def summarize(
    start: date,
    end: date,
    alerts: dict[str, float],
    person_alert: float | None,
    project: str | None = None,
    sort: str = DEFAULT_SORT,
    hidden_people: frozenset[str] | set[str] = frozenset(HIDDEN_PEOPLE_DEFAULT),
) -> Summary:
    """alerts：各專案的「累計」提醒金額；person_alert：每人「每月」提醒金額。只標紅，不擋。

    project：只看這個專案（None＝全部）。會影響依專案、依人、類別、模型；
    不影響頂端的本月總覽、「未分類」佔比、每人本月提醒（這些都是全公司／全部專案的數字）。
    sort：依專案、依人、依模型的排序（spend／count／name）。
    hidden_people：不列在「依人」與專案各同仁明細的帳號（系統、示範帳號）；花費仍算進所有合計。
    已刪除的專案（Open WebUI 沒有這個群組）不列在「依專案」與專案選單；依人的各專案長條併成灰色「已刪除的專案」。
    """
    if sort not in SORTS:
        sort = DEFAULT_SORT
    today = today_local()
    month_start = today.replace(day=1)
    # 一次讀進全部紀錄：專案提醒看「專案開始至今的累計」，每人提醒看「本月至今」，
    # 其他圖表只用所選期間。（同一對話的背景請求也因此能跨期間歸回專案。）
    all_rows = fetch_rows(HISTORY_START, max(end, today))
    period_rows = [r for r in all_rows if start <= r.when.date() <= end]
    active, closed, group_error = fetch_groups()

    s = Summary(start=start, end=end, project=project, sort=sort)
    if group_error:
        s.notes.append(group_error)

    def is_deleted(name: str) -> bool:
        # 讀不到群組時不藏任何專案；網址直接指定的已刪除專案照樣顯示
        return (not group_error and name != project
                and project_status(name, active, closed) == STATUS_DELETED)

    # 專案下拉選單：進行中的專案 + 這段期間有花費的專案（含結案、未分類；不含已刪除）
    options = {n for n in set(active) | {r.project for r in period_rows} if not is_deleted(n)}
    options.add(UNCLASSIFIED)
    if project:
        options.add(project)
    s.project_options = sorted(options, key=lambda n: (n == UNCLASSIFIED, n))

    rows = [r for r in period_rows if r.project == project] if project else period_rows
    s.total = sum(r.spend for r in rows)
    s.count = len(rows)

    # 依專案（含進行中但這段期間沒花費的專案）
    proj_spend: dict[str, float] = defaultdict(float)
    proj_count: dict[str, int] = defaultdict(int)
    proj_people: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0, set()]))
    for r in rows:
        proj_spend[r.project] += r.spend
        proj_count[r.project] += 1
        cell = proj_people[r.project][r.person]
        cell[0] += r.spend
        cell[1] += 1
        cell[2].add(r.model)
    proj_total: dict[str, float] = defaultdict(float)
    for r in all_rows:
        proj_total[r.project] += r.spend
    for name in ([project] if project else active):
        proj_spend.setdefault(name, 0.0)
    for name, spend in proj_spend.items():
        if is_deleted(name):
            continue
        alert = alerts.get(name)
        total = proj_total.get(name, 0.0)
        people = [
            {
                "person": p,
                "spend": v[0],
                "count": v[1],
                "share": _share(v[0], spend),
                "models": "、".join(sorted(v[2])),
            }
            for p, v in proj_people[name].items()
            if p not in hidden_people
        ]
        segments = _person_segments(people, spend)
        people.sort(key=_sort_key(sort, "person"))
        s.projects.append(
            {
                "name": name,
                "status": project_status(name, active, closed),
                "spend": spend,
                "share": _share(spend, s.total),
                "total": total,
                "count": proj_count.get(name, 0),
                "alert": alert,
                "over": alert is not None and name != UNCLASSIFIED and total > alert,
                "people": people,
                "segments": segments,
            }
        )
    s.projects.sort(key=_sort_key(sort, "name"))

    # 依人（每人本月提醒：本月至今、全部專案合計 ÷ 每人每月提醒金額；超過只標紅，不擋）
    person_spend: dict[str, float] = defaultdict(float)
    person_count: dict[str, int] = defaultdict(int)
    person_projects: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
    person_models: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
    person_month: dict[str, float] = defaultdict(float)
    for r in rows:
        if r.person in hidden_people:
            continue
        person_spend[r.person] += r.spend
        person_count[r.person] += 1
        cell = person_projects[r.person][DELETED_LABEL if is_deleted(r.project) else r.project]
        cell[0] += r.spend
        cell[1] += 1
        mcell = person_models[r.person][r.model]
        mcell[0] += r.spend
        mcell[1] += 1
    for r in all_rows:
        if month_start <= r.when.date() <= today:
            person_month[r.person] += r.spend
    for person, spend in person_spend.items():
        mtd = person_month.get(person, 0.0)
        projects = [
            {"project": p, "spend": v[0], "count": v[1], "share": _share(v[0], spend)}
            for p, v in person_projects[person].items()
        ]
        # 各專案分段長條：這個人花最多的專案第一色（依人卡片＝陶土色），依序往下；明細表用同一個色塊
        segments = _project_segments({d["project"]: d["spend"] for d in projects}, spend)
        slot_of = {g["label"]: g["slot"] for g in segments}
        for d in projects:
            d["slot"] = slot_of.get(d["project"], 0)
        projects.sort(key=_sort_key(sort, "project"))
        s.people.append(
            {
                "person": person,
                "spend": spend,
                "share": _share(spend, s.total),
                "count": person_count[person],
                # 點「N 次」彈出的小框：這個人在所選期間用了哪些模型（次數多→少）
                "models": sorted(
                    (
                        {"model": model_label(k), "count": v[1], "spend": v[0],
                         "share": _share(v[1], person_count[person])}
                        for k, v in person_models[person].items()
                    ),
                    key=lambda x: (-x["count"], -x["spend"], x["model"]),
                ),
                "projects": projects,
                "segments": segments,
                "alert": person_alert,
                "month_spend": mtd,
                "pct": (mtd / person_alert * 100) if person_alert else None,
                "over": bool(person_alert) and mtd > person_alert,
            }
        )
    s.people.sort(key=_sort_key(sort, "person"))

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
        {"model": k, "spend": v[0], "share": _share(v[0], s.total), "count": v[1], "category": v[2]}
        for k, v in model_spend.items()
    ]
    s.models.sort(key=_sort_key(sort, "model"))

    # 「內部／未分類」佔比：全公司、只看文字（圖片／影片本來就可能記不到專案）
    text_total = sum(r.spend for r in period_rows if r.category == "文字")
    text_unclassified = sum(
        r.spend for r in period_rows if r.category == "文字" and r.project == UNCLASSIFIED
    )
    s.unclassified_total = sum(r.spend for r in period_rows if r.project == UNCLASSIFIED)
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

    # 預算進度條：本月至今依專案分段。長條全長＝公司每月預算；超過預算時全長改成本月花費。
    is_deleted = _deleted_checker()
    by_project: dict[str, float] = defaultdict(float)
    for r in fetch_rows(this_start, today):
        by_project[DELETED_LABEL if is_deleted(r.project) else r.project] += r.spend
    scale = max(company_budget or 0.0, mtd) or 1.0
    segments = _project_segments(by_project, mtd, scale)
    return {
        "month_label": f"{today.year} 年 {today.month} 月",
        "mtd": mtd,
        "last_same": last_same,
        "last_full": last_full,
        "change_pct": change,
        "budget": company_budget,
        "budget_pct": (mtd / company_budget * 100) if company_budget else None,
        "segments": segments,
        "remaining": max((company_budget or 0.0) - mtd, 0.0),
        "remaining_width": _share(max((company_budget or 0.0) - mtd, 0.0), scale),
    }


def _project_segments(by_project: dict[str, float], whole: float, scale: float | None = None) -> list:
    """專案分段長條（頭條預算進度條、依人的各專案長條）：每個專案一段，
    依花費由大到小給顏色編號 1～8（頂端用 --p 藍色優先、依人卡片用 --q 陶土色優先，見 static/style.css）。

    超過 8 個專案時前 7 個上色、其餘併成灰色「其他 N 個專案」；「已刪除的專案」固定灰色放最後。
    share＝佔 whole 的 %；width＝佔長條全長 scale 的 %（scale 省略＝whole）。
    """
    scale = scale or whole

    def seg(slot, label, short, v):
        return {"slot": slot, "label": label, "short": short, "spend": v,
                "share": _share(v, whole), "width": _share(v, scale)}

    ranked = sorted(
        ((n, v) for n, v in by_project.items() if v > 0 and n != DELETED_LABEL),
        key=lambda kv: (-kv[1], kv[0]),
    )
    named = ranked if len(ranked) <= SEGMENT_SLOTS else ranked[: SEGMENT_SLOTS - 1]
    segments = [seg(i, n, n, v) for i, (n, v) in enumerate(named, start=1)]
    rest = ranked[len(named):]
    if rest:
        v = sum(x[1] for x in rest)
        segments.append(seg(0, "、".join(x[0] for x in rest), f"其他 {len(rest)} 個專案", v))
    if by_project.get(DELETED_LABEL, 0) > 0:
        segments.append(seg(0, DELETED_LABEL, DELETED_LABEL, by_project[DELETED_LABEL]))
    return segments


def _deleted_checker():
    """回傳判斷「已刪除專案」的函式。讀不到群組時一律當成沒刪除（避免全部被藏起來）。"""
    active, closed, group_error = fetch_groups()
    if group_error:
        return lambda name: False
    return lambda name: project_status(name, active, closed) == STATUS_DELETED


def export_rows(start: date, end: date, project: str | None = None) -> list[dict]:
    """CSV 用：依「日期 × 專案 × 同仁 × 模型」彙總。project：只匯出這個專案。"""
    rows = fetch_rows(start, end)
    if project:
        rows = [r for r in rows if r.project == project]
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
