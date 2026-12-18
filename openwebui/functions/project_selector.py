"""
title: 專案選單（AI Hub 記帳）
author: ai-hub
version: 2.5.0
description: 自動判斷每筆請求屬於哪個專案（對話所在的專案資料夾 → 手動選擇 → 唯一參與的專案 → 內部／未分類），貼上專案標籤給 LiteLLM 記帳，並在回覆上方顯示「記帳專案」。專案資料夾自動掛上同名的專案知識庫。專案 = Open WebUI 群組。
"""

# =====================================================================
# 安裝方式（管理者）：
#   管理者面板 → 函式（Functions）→ ＋ → 函式 ID 填 project_selector → 貼上本檔全部內容
#   → 儲存 → 打開「啟用」→ 在「⋯」選單打開「全域（Global）」，讓所有模型都套用。
#
# 專案規則（與儀表板共用，改規則要兩邊一起改）：
#   * 每個 Open WebUI「群組」就是一個專案，群組名稱 = 專案名稱。
#   * 群組名稱以「[結案]」開頭 → 已結案；以「[非專案]」開頭 → 不是專案。
#   * 同仁只能記到自己所屬群組的專案。
#
# 每筆請求記到哪個專案（依序，第一個成立的就用）：
#   1. 對話放在「專案資料夾」裡（資料夾或它的上層資料夾名稱 = 同仁所屬的專案）→ 該專案
#   2. 同仁在「控制選項 → 設定項目 → 函式 → 專案選單」手動選了某個專案 → 該專案
#      （選的專案已結案、或同仁已不在其中 → 不擋下，改用 3、4 自動判斷，並在「記帳專案」說明）
#   3. 同仁只屬於一個專案 → 該專案
#   4. 其他 → 內部／未分類
#
# 專案資料夾會自動建立：外掛在背景每分鐘檢查一次群組成員，同仁被加進專案群組後
# 約 1 分鐘內，他的側邊欄就會出現同名資料夾（重新整理頁面即可看到），不用等任何人發訊息。
# 例外：Open WebUI 剛重啟、還沒有任何人發過訊息時，背景檢查要等第一則訊息才會開始。
# 同仁只要在那個資料夾裡開新對話。
#
# 專案知識庫（2.3.0 起）：知識庫名稱是「專案名｜專案知識庫」時，背景檢查會把它掛到每位成員的
# 同名專案資料夾（資料夾設定 → 知識庫）。每個資料夾只自動掛一次，同仁自己拿掉就不會再掛回去。
# 掛上後 AI 會在需要時自己查這個知識庫，同仁不用打 #。另外每筆請求只要判斷出專案、且該專案有
# 知識庫，就在系統提示加一句「需要客戶偏好、品牌規範、過往決策時先查知識庫」（不強制每次都查）。
# 2.4.0 起只認管理者建立的知識庫（同仁有建知識庫權限後，自己建的同名知識庫不會被自動掛上），
# 提示也告訴 AI：同仁要求時可用「加入專案知識庫」工具新增內容，內容衝突時以日期較新的為準。
#
# 人的身分不靠這個外掛：Open WebUI 後端會自動把登入者 email 放在
# X-OpenWebUI-User-Email 標頭送給 LiteLLM。就算這個外掛故障或被停用，
# 花費仍然會記到人，只是專案會變成未分類。
# =====================================================================

import asyncio
import logging
import sys
from typing import Optional

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

AUTO = "自動（依專案資料夾）"
UNCLASSIFIED = "內部／未分類"
TAG_PREFIX = "project:"
CLOSED_PREFIX = "[結案]"
NON_PROJECT_PREFIX = "[非專案]"
FOLDER_SYNC_SECONDS = 60
MAX_FOLDER_DEPTH = 10
KB_SUFFIX = "｜專案知識庫"
KB_META_KEY = "aihub_project_kb"  # 資料夾 meta：已自動掛過的知識庫 id（同仁拿掉就不再掛回去）

# 背景檢查的工作存在 sys 上（不是本模組），這樣管理者更新外掛、模組重新載入時，
# 新版會先停掉舊版的背景檢查，不會兩份同時跑而建出重複資料夾。
_SYNC_TASK_ATTR = "_aihub_project_folder_sync_task"


def _is_project_group(name: str) -> bool:
    name = (name or "").strip()
    return bool(name) and not (
        name.startswith(CLOSED_PREFIX) or name.startswith(NON_PROJECT_PREFIX)
    )


def _query(sql: str, params: dict) -> list:
    """用 Open WebUI 內建的同步資料庫連線做唯讀查詢。

    Open WebUI 0.13 起群組函式都是 async，但下拉選單的選項函式必須是同步的，
    所以群組查詢統一用這裡。資料表：group（群組）、group_member（成員）。
    升級 Open WebUI 後若選單變空，先檢查這兩個表是否改名。
    """
    from sqlalchemy import text  # Open WebUI 內建
    from open_webui.internal.db import SessionLocal  # 只在 Open WebUI 裡面才有

    session = SessionLocal()
    try:
        return list(session.execute(text(sql), params))
    finally:
        session.close()


def project_names_for_user(user_id: Optional[str]) -> list:
    """這位使用者所屬的進行中專案（已排序）。"""
    if not user_id:
        return []
    rows = _query(
        'SELECT g.name FROM "group" g JOIN group_member m ON m.group_id = g.id '
        "WHERE m.user_id = :uid",
        {"uid": user_id},
    )
    names = {str(r[0] or "").strip() for r in rows}
    return sorted(n for n in names if _is_project_group(n))


def all_project_memberships() -> dict:
    """{使用者 id: {專案名稱, ...}}，只含進行中專案。"""
    rows = _query(
        'SELECT m.user_id, g.name FROM "group" g JOIN group_member m ON m.group_id = g.id',
        {},
    )
    result: dict = {}
    for user_id, name in rows:
        name = str(name or "").strip()
        if _is_project_group(name):
            result.setdefault(str(user_id), set()).add(name)
    return result


def project_knowledge_bases() -> dict:
    """{專案名稱: (知識庫 id, 知識庫名稱)}，只認管理者建立、名稱是「專案名｜專案知識庫」的知識庫。"""
    rows = _query(
        'SELECT k.id, k.name FROM knowledge k JOIN "user" u ON u.id = k.user_id '
        "WHERE k.name LIKE :pat AND u.role = 'admin' ORDER BY k.created_at DESC",
        {"pat": "%" + KB_SUFFIX},
    )
    result = {}
    for kid, name in rows:
        name = str(name or "").strip()
        project = name[: -len(KB_SUFFIX)].strip()
        if project and _is_project_group(project):
            result[project] = (str(kid), name)
    return result


async def attach_project_knowledge(folder, user_id: str, kb: tuple) -> None:
    """把專案知識庫掛到專案資料夾；每個資料夾只自動掛一次。"""
    from open_webui.models.folders import FolderUpdateForm, Folders

    kid, kb_name = kb
    meta = dict(folder.meta or {})
    if meta.get(KB_META_KEY) == kid:
        return  # 掛過了（同仁之後自己拿掉也尊重，不再掛回去）
    files = list((folder.data or {}).get("files") or [])
    if not any(isinstance(f, dict) and f.get("id") == kid for f in files):
        files.append({"type": "collection", "id": kid, "name": kb_name})
    meta[KB_META_KEY] = kid
    await Folders.update_folder_by_id_and_user_id(
        folder.id, user_id, FolderUpdateForm(data={"files": files}, meta=meta)
    )
    log.info("[專案選單] 已替使用者 %s 的「%s」資料夾掛上知識庫", user_id, folder.name)


async def sync_project_folders() -> None:
    """替每位專案成員建立同名的「專案資料夾」（只新增、不刪除、不改名），並掛上專案知識庫。"""
    from open_webui.models.folders import FolderForm, Folders

    memberships = await asyncio.to_thread(all_project_memberships)
    try:
        knowledge = await asyncio.to_thread(project_knowledge_bases)
    except Exception:
        log.exception("[專案選單] 讀取專案知識庫失敗")
        knowledge = {}
    for user_id, projects in memberships.items():
        try:
            existing = await Folders.get_folders_by_user_id(user_id)
            root_names = {
                (f.name or "").strip() for f in existing if not getattr(f, "parent_id", None)
            }
            for project in sorted(projects - root_names):
                await Folders.insert_new_folder(user_id, FolderForm(name=project))
                log.info("[專案選單] 已替使用者 %s 建立專案資料夾「%s」", user_id, project)
            if not knowledge:
                continue
            if projects - root_names:
                existing = await Folders.get_folders_by_user_id(user_id)
            for folder in existing:
                name = (folder.name or "").strip()
                if getattr(folder, "parent_id", None) or name not in projects or name not in knowledge:
                    continue
                await attach_project_knowledge(folder, user_id, knowledge[name])
        except Exception:
            log.exception("[專案選單] 建立 %s 的專案資料夾失敗", user_id)


def add_knowledge_hint(body: dict, project: str, kb_name: str) -> None:
    """在系統提示加一句：這個專案有知識庫，需要時先查（不強制每次都查）。"""
    hint = (
        f"這段對話屬於「{project}」專案。專案共用知識庫「{kb_name}」記錄了客戶偏好、品牌規範、"
        "已定案與被否決的方向、重要文字和過往提示詞。需要這些資訊（例如做新的提案、文案、視覺，"
        "或回答這個客戶過去怎麼做）時，先用知識庫搜尋工具查這個知識庫再回答，並遵守裡面的偏好與禁用事項；"
        "標「待確認」的內容不要當成定案；同一件事有新舊不同說法時，以日期較新的為準。一般問題不需要查。"
        "使用者要求把新的決定、偏好或定稿內容記到專案知識庫時，用「加入專案知識庫」工具"
        "（add_to_project_knowledge）新增一筆；使用者沒有要求就不要寫入。"
    )
    append_system(body, hint)


# 圖片、影片的使用規則（2026-12-18）：「圖片」開關預設開啟後，避免沒要圖卻生圖；要延續前一張圖時用改圖，不要重畫
MEDIA_HINT = (
    "圖片與影片規則：只有使用者明確要圖片（畫、生圖、做一張圖、海報、插畫、改這張圖等）才呼叫生圖或改圖；"
    "只是要點子、方向、文案、說明或流程時，用文字回答，需要的話最後問要不要畫出來。"
    "影片（generate_video）費用高，只有使用者明確要影片、短片、MP4 時才做；要 GIF 用 create_gif。"
)
EDIT_HINT = (
    "改圖規則：使用者要延續、保留或參考這段對話中先前任何一張圖片（上傳的或生成的）的元素"
    "（角色、商品、Logo、構圖、配色、風格、文字）時，一律用 edit_image，把那張圖的網址放進 image_urls"
    "（生成的圖網址在先前生圖或改圖工具結果的 images[].url，例如 /api/v1/files/…/content；"
    "要合併多張就全部放進去），不要用 generate_image 重畫，因為 generate_image 看不到先前的圖、一定會畫得不一樣。"
    "只有使用者要一張和先前無關的全新圖片時才用 generate_image。"
)


def append_system(body: dict, hint: str) -> None:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return
    if messages and messages[0].get("role") == "system" and isinstance(messages[0].get("content"), str):
        if hint in messages[0]["content"]:
            return
        messages[0]["content"] = messages[0]["content"].rstrip() + "\n\n" + hint
    else:
        messages.insert(0, {"role": "system", "content": hint})


async def _folder_sync_loop() -> None:
    while True:
        try:
            await sync_project_folders()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("[專案選單] 同步專案資料夾失敗")
        await asyncio.sleep(FOLDER_SYNC_SECONDS)


def _ensure_folder_sync_loop(restart: bool = False) -> None:
    """確保背景每分鐘檢查一次專案資料夾（整個 Open WebUI 只跑一份）。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # 不在事件迴圈裡（例如單純匯入檢查），等第一則訊息再啟動
    task = getattr(sys, _SYNC_TASK_ATTR, None)
    if task is not None and not task.done():
        if not restart:
            return
        task.cancel()
    setattr(sys, _SYNC_TASK_ATTR, loop.create_task(_folder_sync_loop()))


# 模組載入時（管理者儲存外掛、或第一則訊息時）就啟動；已有舊版在跑就換成新版
_ensure_folder_sync_loop(restart=True)


async def folder_project(metadata: dict, user_id: str, allowed: list) -> Optional[str]:
    """對話所在資料夾（含上層資料夾）若是同仁所屬專案，回傳專案名稱。"""
    from open_webui.models.chats import Chats
    from open_webui.models.folders import Folders

    folder_id = metadata.get("folder_id")
    chat_id = metadata.get("chat_id")
    if not folder_id and chat_id and not str(chat_id).startswith("local:"):
        folder_id = await Chats.get_chat_folder_id(chat_id, user_id)

    depth = 0
    while folder_id and depth < MAX_FOLDER_DEPTH:
        folder = await Folders.get_folder_by_id(folder_id)
        if not folder or folder.user_id != user_id:
            return None
        name = (folder.name or "").strip()
        if name in allowed:
            return name
        folder_id = folder.parent_id
        depth += 1
    return None


class Filter:
    class Valves(BaseModel):
        priority: int = Field(
            default=0, description="執行順序（數字越小越先執行），一般不用改"
        )

    class UserValves(BaseModel):
        current_project: str = Field(
            default=AUTO,
            title="目前專案",
            description="一般不用改：放在專案資料夾裡的對話會自動記到該專案。"
            "只有不在專案資料夾時，才會用這裡選的專案。",
            json_schema_extra={
                "input": {"type": "select", "options": "get_project_options"}
            },
        )

        @classmethod
        def get_project_options(cls, __user__=None) -> list:
            options = [AUTO, UNCLASSIFIED]
            try:
                options += project_names_for_user((__user__ or {}).get("id"))
            except Exception:
                log.exception("[專案選單] 讀取群組失敗")
            return options

    def __init__(self):
        self.valves = self.Valves()

    async def inlet(
        self,
        body: dict,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> dict:
        user = __user__ or {}
        user_id = user.get("id")
        metadata = __metadata__ or {}
        selected = str(getattr(user.get("valves"), "current_project", None) or AUTO).strip()

        # 背景檢查若還沒啟動（或意外停了）就啟動它；不影響這筆請求
        _ensure_folder_sync_loop()

        try:
            allowed = await asyncio.to_thread(project_names_for_user, user_id)
        except Exception:
            log.exception("[專案選單] 讀取專案失敗，本筆記為未分類")
            allowed = None

        project, reason = UNCLASSIFIED, "未指定專案"
        if allowed is None:
            reason = "系統暫時讀不到專案"
        else:
            in_folder = None
            try:
                in_folder = await folder_project(metadata, user_id, allowed)
            except Exception:
                log.exception("[專案選單] 讀取對話資料夾失敗")

            # 手動選過、但已結案或已不是成員的專案：不擋下，當成「自動」處理，並在狀態列說明
            stale = selected not in (AUTO, UNCLASSIFIED) and selected not in allowed
            if stale:
                selected = AUTO

            if in_folder:
                project, reason = in_folder, "依專案資料夾"
            elif selected not in (AUTO, UNCLASSIFIED):
                project, reason = selected, "手動選擇"
            elif selected == AUTO and len(allowed) == 1:
                project, reason = allowed[0], "你唯一參與的專案"
            if stale and not in_folder:
                reason += "；你之前選的專案已結案或你已不在其中，已改為自動判斷"

        # 一律覆寫，不接受使用者自己送來的標籤（避免記到別人的專案）
        body["tags"] = [TAG_PREFIX + project]

        # 這個專案有知識庫：提醒 AI 需要時先查（背景工作如自動標題不加）
        if project != UNCLASSIFIED and not metadata.get("task"):
            try:
                kb = (await asyncio.to_thread(project_knowledge_bases)).get(project)
                if kb:
                    add_knowledge_hint(body, project, kb[1])
            except Exception:
                log.exception("[專案選單] 加入知識庫提示失敗")

        # 圖片、影片規則（背景工作不加）；「圖片」開關打開時再加改圖規則
        if not metadata.get("task"):
            features = body.get("features") or metadata.get("features") or {}
            append_system(body, MEDIA_HINT)
            if features.get("image_generation"):
                append_system(body, EDIT_HINT)

        if __event_emitter__:
            try:
                await __event_emitter__(
                    {
                        "type": "status",
                        "data": {"description": f"記帳專案：{project}（{reason}）", "done": True},
                    }
                )
            except Exception:
                log.exception("[專案選單] 顯示記帳專案失敗")
        return body
