"""
title: 加入專案知識庫
author: AI Hub
version: 1.0.0
description: 在專案資料夾裡，把新的決定、客戶偏好、定稿文字等整理成一筆筆記，直接加進該專案的共用知識庫（「專案名｜專案知識庫」）。只能新增，不能修改或刪除既有內容；只有該專案成員可以加。
"""

# 安裝／更新：powershell -ExecutionPolicy Bypass -File .\scripts\install-tool.ps1 -Tool project_knowledge
# 做的事：
#   1. 從對話所在資料夾（含上層）找出專案名稱，確認使用者是該專案群組成員。
#   2. 找管理者建立的「專案名｜專案知識庫」。同仁自己建的同名知識庫不算。
#   3. 把內容存成一個 Markdown 檔（擁有者＝同仁，檔名含日期與新增者），加進知識庫並建立索引。
# 只會新增檔案；不提供修改、刪除、改權限。寫入用伺服器端權限，所以專案成員不需要知識庫的「可編輯」權限。

import io
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

KB_SUFFIX = "｜專案知識庫"
CLOSED_PREFIX = "[結案]"
NON_PROJECT_PREFIX = "[非專案]"
MAX_FOLDER_DEPTH = 10
MIN_CHARS = 20
MAX_CHARS = 20000
TAIPEI = timezone(timedelta(hours=8))


def err(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


def _is_project_group(name: str) -> bool:
    name = (name or "").strip()
    return bool(name) and not (name.startswith(CLOSED_PREFIX) or name.startswith(NON_PROJECT_PREFIX))


def _query(sql: str, params: dict) -> list:
    from sqlalchemy import text
    from open_webui.internal.db import SessionLocal

    session = SessionLocal()
    try:
        return list(session.execute(text(sql), params))
    finally:
        session.close()


def _clean(text: str, limit: int) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(text or ""))
    return text.strip()[:limit]


def _clean_title(title: str) -> str:
    title = re.sub(r'[\x00-\x1f<>:"/\\|?*#]', "", str(title or "")).strip(" .")
    return re.sub(r"\s+", " ", title)[:40].strip(" .")


async def _project_of_chat(metadata: dict, chat_id: str, user_id: str, projects: list):
    """對話所在資料夾（含上層）若是使用者所屬專案，回傳專案名稱。"""
    from open_webui.models.chats import Chats
    from open_webui.models.folders import Folders

    folder_id = (metadata or {}).get("folder_id")
    if not folder_id and chat_id and not str(chat_id).startswith("local:"):
        folder_id = await Chats.get_chat_folder_id(chat_id, user_id)
    depth = 0
    while folder_id and depth < MAX_FOLDER_DEPTH:
        folder = await Folders.get_folder_by_id(folder_id)
        if not folder or folder.user_id != user_id:
            return None
        name = (folder.name or "").strip()
        if name in projects:
            return name
        folder_id = folder.parent_id
        depth += 1
    return None


def _user_projects(user_id: str) -> list:
    rows = _query(
        'SELECT g.name FROM "group" g JOIN group_member m ON m.group_id = g.id WHERE m.user_id = :uid',
        {"uid": user_id},
    )
    return sorted({str(r[0] or "").strip() for r in rows} - {""})


def _project_kb(project: str):
    """管理者建立的「專案名｜專案知識庫」；沒有就回 None。"""
    rows = _query(
        'SELECT k.id, k.name FROM knowledge k JOIN "user" u ON u.id = k.user_id '
        "WHERE k.name = :name AND u.role = 'admin' ORDER BY k.created_at LIMIT 1",
        {"name": project + KB_SUFFIX},
    )
    return (str(rows[0][0]), str(rows[0][1])) if rows else None


class Tools:
    class Valves(BaseModel):
        enabled: bool = Field(default=True, description="關掉後 AI 就不能把內容加進專案知識庫")

    def __init__(self):
        self.valves = self.Valves()

    async def add_to_project_knowledge(
        self,
        title: str,
        content: str,
        status: str = "已定案",
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __chat_id__: str = None,
        __event_emitter__=None,
    ) -> str:
        """
        把一筆新的專案知識加進目前專案資料夾的共用知識庫，之後同專案的同仁開新對話時 AI 也查得到。
        只在使用者要求「記到／加進／存到專案知識庫」時使用，不要主動寫入。
        只能新增，不能修改或刪除知識庫裡的舊內容；舊內容過時時，寫一筆新的並在內容中說明取代了什麼。
        寫入前把要點整理清楚：客戶偏好、已定案或被否決的方向（含原因）、定稿文字、品牌規範、好用的提示詞等，
        用條列 Markdown，寫清楚是哪個品項／活動，不要整段貼對話紀錄，不要放密碼、個資或報價以外的敏感資料。
        :param title: 這筆知識的簡短標題（20 字內），例如「OUTLANDER 主視覺色調定案」
        :param content: 要加入的內容（Markdown 條列），20 到 20000 字
        :param status: 「已定案」或「待確認」；尚未經客戶或主管確認的請填「待確認」
        :return: 結果（JSON）
        """
        if not self.valves.enabled:
            return err("管理者已關閉「加入專案知識庫」。")
        if not __user__ or not __user__.get("id"):
            return err("找不到使用者。")
        user_id = __user__["id"]
        title = _clean_title(title)
        content = _clean(content, MAX_CHARS + 1)
        status = "待確認" if "待" in str(status or "") else "已定案"
        if not title:
            return err("請給這筆知識一個簡短標題。")
        if len(content) < MIN_CHARS:
            return err("內容太短，請整理成完整的要點再加入。")
        if len(content) > MAX_CHARS:
            return err(f"內容超過 {MAX_CHARS} 字，請精簡成重點，或分成幾筆加入。")

        try:
            projects = [p for p in _user_projects(user_id) if _is_project_group(p)]
            project = await _project_of_chat(__metadata__ or {}, __chat_id__, user_id, projects)
            if not project:
                return err(
                    "這段對話不在你所屬專案的資料夾裡，無法判斷要加進哪個專案知識庫。"
                    "請使用者把對話移到該專案資料夾（左側資料夾），再請你加入一次。"
                )
            kb = _project_kb(project)
            if not kb:
                return err(f"「{project}」專案還沒有專案知識庫，請使用者聯絡管理者建立。")
            kid, kb_name = kb

            from fastapi import UploadFile
            from open_webui.internal.db import get_async_db
            from open_webui.models.files import Files
            from open_webui.models.knowledge import Knowledges
            from open_webui.models.users import Users
            from open_webui.routers.files import upload_file_handler
            from open_webui.routers.retrieval import ProcessFileForm, process_file

            user = await Users.get_user_by_id(user_id)
            admin_rows = _query("SELECT id FROM \"user\" WHERE role = 'admin' ORDER BY created_at LIMIT 1", {})
            admin = await Users.get_user_by_id(str(admin_rows[0][0])) if admin_rows else None
            if not user or not admin:
                return err("找不到使用者或管理者帳號。")

            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": f"加入「{kb_name}」…", "done": False}})

            now = datetime.now(TAIPEI)
            author = (user.name or "").strip() or "同仁"
            body = (
                f"# {title}\n\n"
                f"- 專案：{project}\n"
                f"- 狀態：{status}\n"
                f"- 新增日期：{now:%Y-%m-%d}\n"
                f"- 新增者：{author}（在 AI Hub 對話中加入）\n\n"
                f"{content}\n"
            )
            filename = f"{now:%Y-%m-%d} {title}（{_clean_title(author) or '同仁'}）.md"
            upload = UploadFile(
                file=io.BytesIO(body.encode("utf-8")),
                filename=filename,
                headers={"content-type": "text/markdown"},
            )
            item = await upload_file_handler(
                __request__, file=upload, metadata={"aihub_project_kb_entry": project}, process=False, user=user
            )
            linked = False
            try:
                # 先建立這個檔案自己的索引（擁有者＝同仁），再加進知識庫並建立知識庫索引。
                # 寫入知識庫用管理者身分（前面已確認是專案成員），所以不需要知識庫的「可編輯」權限。
                async with get_async_db() as db:
                    await process_file(__request__, ProcessFileForm(file_id=item.id), user=user, db=db)
                linked = await Knowledges.add_file_to_knowledge_by_id(knowledge_id=kid, file_id=item.id, user_id=user_id)
                if not linked:
                    raise RuntimeError("無法把檔案連結到知識庫")
                async with get_async_db() as db:
                    await process_file(__request__, ProcessFileForm(file_id=item.id, collection_name=kid), user=admin, db=db)
            except Exception:
                # 失敗就整筆收回，不留半套資料
                try:
                    if linked:
                        await Knowledges.remove_file_from_knowledge_by_id(kid, item.id)
                    await Files.delete_file_by_id(item.id)
                except Exception:
                    log.exception("[專案知識庫] 收回失敗的檔案時出錯：%s", item.id)
                raise
            saved = await Files.get_file_by_id(item.id)
            log.info("[專案知識庫] %s 加入 %s：%s", user_id, kb_name, filename)

            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": f"已加入「{kb_name}」", "done": True}})
            return json.dumps(
                {
                    "ok": True,
                    "knowledge_base": kb_name,
                    "file": filename,
                    "status": status,
                    "indexed": bool(saved and (saved.data or {}).get("content")),
                    "note": "已加入。告訴使用者已加入哪個知識庫與檔名；之後同專案同仁在專案資料夾開新對話時就查得到。"
                    "如需修改或刪除，請使用者聯絡管理者。",
                },
                ensure_ascii=False,
            )
        except Exception as e:
            log.exception("[專案知識庫] 加入失敗")
            if __event_emitter__:
                await __event_emitter__({"type": "status", "data": {"description": "加入專案知識庫失敗", "done": True}})
            return err(f"加入失敗：{e}")
