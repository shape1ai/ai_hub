"""
title: 產生檔案（TXT／Markdown）
author: AI Hub
version: 1.0.0
description: 讓 AI 把內容存成 .txt 或 .md 檔，回覆裡會出現檔案，點檔名即可下載。只有本人（與管理者）下載得到。
"""

# 安裝／更新：powershell -ExecutionPolicy Bypass -File .\scripts\install-tool.ps1
# 這支工具只做一件事：把 AI 給的文字原封不動存成檔案。不執行任何程式碼、不連外網。
# 檔案存在 Open WebUI 自己的檔案區（和同仁上傳的附件同一個地方），每日備份會一起備份。

import io
import json
import logging
import re

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

FORMATS = {
    "md": ("md", "text/markdown"),
    "markdown": ("md", "text/markdown"),
    "txt": ("txt", "text/plain"),
    "text": ("txt", "text/plain"),
}
DEFAULT_NAME = "AI Hub 檔案"
PREVIEW_CHARS = 20000  # 點檔案時的預覽內容（存在對話裡），超過的部分只在下載的檔案裡


def clean_filename(name: str, ext: str) -> str:
    name = (name or "").strip()
    name = name.replace("\\", "/").split("/")[-1]  # 不允許路徑
    name = re.sub(r"\.(md|markdown|txt|text)$", "", name, flags=re.IGNORECASE)
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "", name).strip(" .")
    name = re.sub(r"\s+", " ", name)[:80].strip(" .")
    return f"{name or DEFAULT_NAME}.{ext}"


class Tools:
    class Valves(BaseModel):
        max_chars: int = Field(
            default=500000, description="單一檔案的字數上限（避免意外產生超大檔案）"
        )

    def __init__(self):
        self.valves = self.Valves()

    async def create_text_file(
        self,
        filename: str,
        content: str,
        format: str = "md",
        __request__=None,
        __user__: dict = None,
        __event_emitter__=None,
        __chat_id__: str = None,
        __message_id__: str = None,
    ) -> str:
        """
        Save text as a downloadable .md (Markdown) or .txt file for the user.
        Use this ONLY when the user asks for a file, download or export (e.g. "做成檔案", "給我 txt", "存成 Markdown", "我要下載").
        Do not use it for normal answers. Put the COMPLETE final text in `content`; it is saved exactly as given.
        For Word, Excel, PowerPoint or PDF requests: explain that only .md and .txt are available right now and offer one of them.
        After success the file is already shown in the chat: do not paste the full content again and do not write a download link yourself.

        :param filename: Short descriptive file name in the user's language, without folder or extension, e.g. "格上專案會議紀錄 2026-12-09".
        :param content: The full text of the file. Use Markdown syntax for "md"; plain text for "txt".
        :param format: "md" (Markdown, the default) or "txt" (plain text).
        :return: JSON with the saved file's name and size.
        """
        try:
            from fastapi import UploadFile
            from starlette.datastructures import Headers

            from open_webui.models.chats import Chats
            from open_webui.models.users import Users
            from open_webui.routers.files import upload_file_handler
        except Exception as e:  # 版本不相容時讓 AI 說清楚，而不是整個回覆出錯
            log.exception("[產生檔案] 載入 Open WebUI 模組失敗")
            return json.dumps({"error": f"檔案功能暫時無法使用：{e}"}, ensure_ascii=False)

        fmt = FORMATS.get((format or "md").strip().lower().lstrip("."))
        if not fmt:
            return json.dumps(
                {"error": "目前只能產生 .md 或 .txt。請改用 md 或 txt，並告訴使用者 Word、Excel、PPT、PDF 還不支援。"},
                ensure_ascii=False,
            )
        ext, content_type = fmt
        if not isinstance(content, str) or not content.strip():
            return json.dumps({"error": "content 是空的，請把完整內容放進 content 再試一次。"}, ensure_ascii=False)
        if len(content) > self.valves.max_chars:
            return json.dumps(
                {"error": f"內容超過 {self.valves.max_chars} 字的上限，請拆成幾個檔案。"}, ensure_ascii=False
            )
        if __request__ is None or not __user__ or not __user__.get("id"):
            return json.dumps({"error": "缺少使用者資訊，無法存檔。"}, ensure_ascii=False)

        user = await Users.get_user_by_id(__user__["id"])
        if not user:
            return json.dumps({"error": "找不到使用者，無法存檔。"}, ensure_ascii=False)

        name = clean_filename(filename, ext)
        data = content.replace("\r\n", "\n").encode("utf-8")
        saved_chat = bool(__chat_id__) and not str(__chat_id__).startswith(("local:", "channel:"))
        metadata = {"source": "aihub_file_output"}
        if saved_chat and __message_id__:
            metadata.update({"chat_id": __chat_id__, "message_id": __message_id__})

        try:
            upload = UploadFile(
                file=io.BytesIO(data),
                filename=name,
                headers=Headers({"content-type": f"{content_type}; charset=utf-8"}),
            )
            item = await upload_file_handler(__request__, file=upload, metadata=metadata, process=False, user=user)
            if saved_chat and __message_id__:
                await Chats.insert_chat_files(
                    chat_id=__chat_id__, message_id=__message_id__, file_ids=[item.id], user_id=user.id
                )
        except Exception as e:
            log.exception("[產生檔案] 存檔失敗")
            return json.dumps({"error": f"存檔失敗：{e}"}, ensure_ascii=False)

        url = f"/api/v1/files/{item.id}/content"
        entry = {
            "type": "file",
            "id": item.id,
            "url": url,
            "name": name,
            "size": len(data),
            "content_type": content_type,
            "file": {"data": {"content": content[:PREVIEW_CHARS]}},
        }
        files = [entry]
        if saved_chat and __message_id__:
            try:
                saved = await Chats.add_message_files_by_id_and_message_id(__chat_id__, __message_id__, [entry])
                if saved:
                    files = saved
            except Exception:
                log.exception("[產生檔案] 檔案已存好，但寫入對話紀錄失敗")

        if __event_emitter__:
            await __event_emitter__({"type": "chat:message:files", "data": {"files": files}})
            return json.dumps(
                {
                    "status": "success",
                    "filename": name,
                    "size_bytes": len(data),
                    "message": "The file is already shown in the chat; the user clicks its name to download it. "
                    "Briefly say what the file contains. Do not paste the content again or write a link.",
                },
                ensure_ascii=False,
            )
        return json.dumps({"status": "success", "filename": name, "url": url}, ensure_ascii=False)
