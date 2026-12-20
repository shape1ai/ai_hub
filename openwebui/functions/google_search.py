"""
title: Google 搜尋
author: AI Hub
version: 1.0.0
description: 打開後，Gemini 會用 Google 搜尋最新資訊再回答，回答下方附 Google 的搜尋建議。
"""

# 安裝／更新：powershell -ExecutionPolicy Bypass -File .\scripts\install-function.ps1 -Function google_search
#   （只掛在 Gemini 聊天模型上，不是全域；預設關閉，同仁在輸入框「＋」裡自己打開）
#
# 做法：
#   - 送出前（inlet）加上 web_search_options，LiteLLM 會轉成 Gemini 的 googleSearch 工具
#     （Grounding with Google Search；搜不搜、搜幾次由 Gemini 自己決定）。
#   - 串流回來時（stream），LiteLLM 會在回應裡附 vertex_ai_grounding_metadata，
#     其中 searchEntryPoint.renderedContent 是 Google 提供的「搜尋建議」HTML。
#     Google 條款規定：有搜尋的回答必須和搜尋建議一起顯示、不得修改或混入其他內容，
#     所以這裡把它原封不動用 embeds 事件顯示在回答下方（Open WebUI 會存進對話紀錄）。
#     外面只包一層 <base target="_blank">，讓建議連結開新分頁（框架內打不開 google.com）。
#   - GPT 不受影響（GPT 用自己的搜尋，這個過濾器沒有掛在 GPT 上）。
#
# 條款：https://aistudio.google.com/docs/terms#grounding-with-google-search
# 費用：每月前 5,000 次搜尋免費，之後每 1,000 次 $14（Gemini 決定搜幾次就算幾次）。

import hashlib
import logging
from collections import OrderedDict

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

ICON = (
    "data:image/svg+xml;base64,"
    "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIj"
    "NmI3MjgwIiBzdHJva2Utd2lkdGg9IjEuOCIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48Y2lyY2xl"
    "IGN4PSIxMSIgY3k9IjExIiByPSI3Ii8+PHBhdGggZD0iTTQgMTFoMTRNMTEgNGMyIDIuMiAyIDExLjggMCAxNE0xMSA0Yy0yIDIuMi0yIDEx"
    "LjggMCAxNE0yMSAyMWwtNC4yLTQuMiIvPjwvc3ZnPg=="
)

WRAPPER = (
    '<!DOCTYPE html><html><head><meta charset="utf-8"><base target="_blank">'
    "<style>html,body{margin:0;padding:0;background:transparent;}</style></head>"
    "<body>{content}</body></html>"
)


def rendered_suggestions(event: dict) -> list[str]:
    """從一段串流資料取出 Google 搜尋建議的 HTML（可能沒有）。"""
    found = []
    meta = event.get("vertex_ai_grounding_metadata")
    for item in meta if isinstance(meta, list) else [meta]:
        if not isinstance(item, dict):
            continue
        entry = item.get("searchEntryPoint") or {}
        html = entry.get("renderedContent") if isinstance(entry, dict) else None
        if isinstance(html, str) and html.strip():
            found.append(html)
    return found


class Filter:
    class Valves(BaseModel):
        priority: int = Field(default=0, description="執行順序")

    def __init__(self):
        self.valves = self.Valves()
        self.toggle = True  # 輸入框「＋」裡出現開關，預設關閉
        self.icon = ICON
        self._shown: "OrderedDict[str, set]" = OrderedDict()  # message_id → 已顯示的搜尋建議

    async def inlet(self, body: dict) -> dict:
        body["web_search_options"] = {}
        return body

    async def stream(self, event: dict, __event_emitter__=None, __metadata__: dict = None) -> dict:
        try:
            if __event_emitter__ and isinstance(event, dict) and event.get("vertex_ai_grounding_metadata"):
                await self._show(event, __event_emitter__, (__metadata__ or {}).get("message_id") or "")
        except Exception:
            log.exception("[Google 搜尋] 顯示搜尋建議失敗")
        return event

    async def _show(self, event, emit, message_id):
        shown = self._shown.setdefault(message_id, set())
        self._shown.move_to_end(message_id)
        while len(self._shown) > 500:
            self._shown.popitem(last=False)
        new = []
        for html in rendered_suggestions(event):
            key = hashlib.sha256(html.encode("utf-8")).hexdigest()
            if key not in shown:
                shown.add(key)
                new.append(WRAPPER.replace("{content}", html))
        if new:
            await emit({"type": "embeds", "data": {"embeds": new}})
