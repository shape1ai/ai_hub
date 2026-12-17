"""
title: 圖片放進程式碼沙盒
author: AI Hub
version: 1.0.0
description: 開啟「程式碼解譯器」時，把這個對話裡的圖片（同仁上傳的與 AI 生成的）也放進沙盒的 /mnt/uploads，讓 AI 能用 Python 處理圖片。
"""

# 安裝／更新：powershell -ExecutionPolicy Bypass -File .\scripts\install-function.ps1 -Function sandbox_images
# 為什麼需要：Open WebUI 0.13 送給沙盒的檔案清單（/mnt/uploads）不含圖片，圖片只會給模型「看」。
# 做法：送出前（inlet）找出這個對話裡屬於該同仁的圖片檔，加進檔案清單；瀏覽器端的沙盒會用同仁自己的登入去下載。
#   - 只在同仁打開「程式碼解譯器」時動作，其他對話完全不受影響。
#   - 加進清單的項目 type 設為 "filesystem"，知識庫檢索會略過，不會拿圖片去做 RAG。
#   - 只放同仁自己擁有的檔案、最多 MAX_IMAGES 張、總大小上限 MAX_TOTAL_MB（太大會拖慢瀏覽器）。

import logging
import re

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

FILE_URL = re.compile(r"/api/v1/files/([0-9a-fA-F-]{36})")
SAFE_NAME = re.compile(r'[\x00-\x1f/\\<>:"|?*]')


def file_ids_in(entries) -> list[str]:
    ids = []
    for f in entries or []:
        if not isinstance(f, dict):
            continue
        fid = f.get("id") or (f.get("file") or {}).get("id")
        if not fid:
            m = FILE_URL.search(str(f.get("url") or ""))
            fid = m.group(1) if m else None
        if fid and fid not in ids:
            ids.append(fid)
    return ids


class Filter:
    class Valves(BaseModel):
        priority: int = Field(default=0, description="執行順序")
        max_images: int = Field(default=8, description="最多放幾張圖（最新的優先）")
        max_total_mb: int = Field(default=40, description="總大小上限（MB）")

    def __init__(self):
        self.valves = self.Valves()

    async def inlet(self, body: dict, __user__: dict = None, __metadata__: dict = None) -> dict:
        features = body.get("features") or {}
        if not features.get("code_interpreter") or not __user__ or not __user__.get("id"):
            return body
        try:
            return await self._add_images(body, __user__["id"], __metadata__ or {})
        except Exception:
            log.exception("[沙盒圖片] 失敗，照原樣送出")
            return body

    async def _add_images(self, body, user_id, metadata):
        from open_webui.models.chats import Chats
        from open_webui.models.files import Files

        # 依時間順序收集：先是對話紀錄，最後是這一則訊息
        candidates = []
        chat_id = metadata.get("chat_id")
        if chat_id and not str(chat_id).startswith(("local:", "channel:")):
            chat = await Chats.get_chat_by_id(chat_id)
            messages = ((chat.chat or {}).get("history") or {}).get("messages") or {} if chat else {}
            for msg in sorted(messages.values(), key=lambda m: m.get("timestamp") or 0):
                candidates += file_ids_in(msg.get("files"))
        candidates += file_ids_in((metadata.get("user_message") or {}).get("files"))

        existing = body.get("files") or []
        already = set(file_ids_in(existing))
        picked, total, used_names = [], 0, set()
        limit = self.valves.max_total_mb * 1024 * 1024
        for fid in reversed(list(dict.fromkeys(candidates))):  # 最新的優先
            if fid in already or len(picked) >= self.valves.max_images:
                continue
            f = await Files.get_file_by_id(fid)
            if not f or f.user_id != user_id:
                continue
            meta = f.meta if isinstance(f.meta, dict) else (f.meta.model_dump() if f.meta else {})
            if not str(meta.get("content_type") or "").startswith("image/"):
                continue
            size = int(meta.get("size") or 0)
            if total + size > limit:
                continue
            name = SAFE_NAME.sub("_", meta.get("name") or f.filename or f"{fid}.png").strip() or f"{fid}.png"
            if name in used_names:
                stem, dot, ext = name.rpartition(".")
                name = f"{stem or name}-{fid[:6]}{dot}{ext}" if dot else f"{name}-{fid[:6]}"
            used_names.add(name)
            total += size
            picked.append({"type": "filesystem", "id": fid, "name": name, "filename": name})
        if not picked:
            return body

        picked.reverse()  # 回到時間順序
        body["files"] = list(existing) + picked
        note = (
            "\n\n##### 對話中的圖片\n"
            "這些圖片已放在 /mnt/uploads/（由舊到新）：" + "、".join(p["name"] for p in picked) + "。\n"
            "要用 Pillow 處理時，程式第一行先寫 `import matplotlib`（沙盒才會載入 Pillow），再 `from PIL import Image`。"
            "沙盒沒有 OpenCV；可用 numpy、scipy、Pillow。若同仁要把圖轉成向量 SVG 或做燙金模擬，優先用 trace_image_to_svg、render_foil_mockup 工具。"
        )
        messages = body.get("messages") or []
        if messages and messages[0].get("role") == "system" and isinstance(messages[0].get("content"), str):
            messages[0]["content"] += note
        else:
            messages.insert(0, {"role": "system", "content": note.strip()})
        body["messages"] = messages
        return body
