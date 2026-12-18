"""
title: 影片生成（Gemini Omni）
author: AI Hub
version: 1.0.0
description: 用 Google 的 Gemini Omni Flash 依文字（可加上對話裡的圖片當參考）生成 3–15 秒、含聲音的短影片，影片直接顯示在對話裡。花費經 LiteLLM 記到同仁與專案。
"""

# 安裝／更新：powershell -ExecutionPolicy Bypass -File .\scripts\install-tool.ps1 -Tool video_tools
# 為什麼要自己做：Gemini API 的 Veo 已在 2026-10-22 停用，現在的影片模型 gemini-omni-1.2-flash 只能用
# Interactions API 呼叫；Open WebUI 0.13.4 內建的影片功能只會呼叫 OpenAI 格式的 /videos，打不到它。
#   - 呼叫 LiteLLM 的 /v1beta/interactions，模型名稱 gemini-omni-video（litellm\config.yaml），
#     金鑰用 Open WebUI 連 LiteLLM 的同一把（管理者面板 → 設定 → 連線），不另外存。
#   - 帶 x-openwebui-user-email 與 x-openwebui-chat-id 標頭：花費記到同仁，儀表板再依對話編號歸到專案。
#   - 價格（2026-12）：720p 約 $0.07／秒、1080p 約 $0.10／秒，影片長度 3–15 秒。

import asyncio
import base64
import io
import json
import logging
import re

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

MODEL = "gemini-omni-video"
PRICE_PER_SECOND = {"720p": 0.07, "1080p": 0.104}
MAX_REFERENCE_IMAGES = 6
_DATA_URL = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.*)$", re.DOTALL)


def err(message: str) -> str:
    return json.dumps({"error": message}, ensure_ascii=False)


def clean_filename(name: str) -> str:
    name = (name or "").strip().replace("\\", "/").split("/")[-1]
    name = re.sub(r"\.(mp4|mov|webm)$", "", name, flags=re.IGNORECASE)
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "", name).strip(" .")
    name = re.sub(r"\s+", " ", name)[:80].strip(" .")
    return f"{name or 'AI Hub 影片'}.mp4"


def images_in_messages(messages) -> list:
    """對話裡所有圖片（依出現順序），回傳 [(mime_type, base64字串)]。"""
    found = []
    for msg in messages or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict) or item.get("type") not in ("image_url", "input_image"):
                continue
            data = item.get("image_url")
            url = data.get("url") if isinstance(data, dict) else data
            m = _DATA_URL.match(url or "")
            if m:
                found.append((m.group(1), m.group(2)))
    return found


async def litellm_connection():
    """Open WebUI 連 LiteLLM 的網址與金鑰（和聊天用的是同一組）。"""
    from open_webui.config import Config

    urls = await Config.get("openai.api_base_urls") or []
    keys = await Config.get("openai.api_keys") or []
    for i, url in enumerate(urls):
        if "litellm" in (url or "") and i < len(keys) and keys[i]:
            return re.sub(r"/v1/?$", "", url.rstrip("/")), keys[i]
    raise RuntimeError("找不到 LiteLLM 連線（管理者面板 → 設定 → 連線）。")


def extract_video(interaction: dict):
    """從 Interactions API 的回應取出影片（base64）與模型說的文字。"""
    video, texts = None, []
    for step in interaction.get("steps") or interaction.get("outputs") or []:
        if not isinstance(step, dict) or step.get("type") not in (None, "model_output"):
            continue
        for part in step.get("content") or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "video" and part.get("data") and not video:
                video = (part.get("mime_type") or "video/mp4", part["data"])
            elif part.get("type") == "text" and part.get("text"):
                texts.append(part["text"])
    return video, " ".join(texts).strip()


async def save_video(name, data: bytes, content_type: str, request, user, emitter, chat_id, message_id, extra):
    from fastapi import UploadFile
    from starlette.datastructures import Headers

    from open_webui.models.chats import Chats
    from open_webui.routers.files import upload_file_handler

    saved_chat = bool(chat_id) and not str(chat_id).startswith(("local:", "channel:"))
    metadata = {"source": "aihub_video_tools"}
    if saved_chat and message_id:
        metadata.update({"chat_id": chat_id, "message_id": message_id})
    upload = UploadFile(file=io.BytesIO(data), filename=name, headers=Headers({"content-type": content_type}))
    item = await upload_file_handler(request, file=upload, metadata=metadata, process=False, user=user)
    if saved_chat and message_id:
        await Chats.insert_chat_files(chat_id=chat_id, message_id=message_id, file_ids=[item.id], user_id=user.id)

    url = f"/api/v1/files/{item.id}/content"
    files = [{"type": "video", "id": item.id, "url": url, "name": name, "content_type": content_type}]
    if saved_chat and message_id:
        try:
            saved = await Chats.add_message_files_by_id_and_message_id(chat_id, message_id, list(files))
            if saved:
                files = saved
        except Exception:
            log.exception("[影片生成] 影片已存好，但寫入對話紀錄失敗")
    result = {"status": "success", "filename": name, "size_bytes": len(data), **extra}
    if emitter:
        await emitter({"type": "chat:message:files", "data": {"files": files}})
        result["message"] = ("The video is already shown in the chat (the user can play and download it). "
                             "Briefly describe it and mention the approximate cost. Do not write a link.")
    else:
        result["url"] = url
    return json.dumps(result, ensure_ascii=False)


class Tools:
    class Valves(BaseModel):
        max_seconds: int = Field(default=15, description="影片最長幾秒（Omni 上限 15）")
        default_seconds: int = Field(default=8, description="同仁沒指定長度時用幾秒")
        allow_1080p: bool = Field(default=True, description="允許 1080p（每秒約 $0.10，720p 約 $0.07）")
        timeout_seconds: int = Field(default=600, description="等候影片完成的上限（秒）")

    def __init__(self):
        self.valves = self.Valves()

    async def generate_video(
        self,
        prompt: str,
        seconds: int = 0,
        aspect_ratio: str = "16:9",
        resolution: str = "720p",
        reference_images: int = 0,
        filename: str = "",
        __messages__: list = None,
        __request__=None,
        __user__: dict = None,
        __event_emitter__=None,
        __chat_id__: str = None,
        __message_id__: str = None,
    ) -> str:
        """
        Generate a short video clip (3-15 seconds, with native audio) with Google's Gemini Omni Flash video model,
        and show it in the chat. Use whenever the user asks for a video / 影片 / 短片 / 動畫 / 動態 / reels clip, or
        to animate an image in the conversation (set reference_images). It costs real money (about US$0.07 per
        second at 720p, about $0.10 per second at 1080p), so if the user gave no length, use the default and tell
        them the cost afterwards; never generate more than one video per request unless asked.
        This tool outputs MP4 only, never GIF. If the user asks for a GIF (or 動圖 / 貼圖), do NOT call it: say
        AI Hub cannot make GIF files yet (and cannot convert the MP4 to GIF), and offer an MP4 clip instead (state
        the approximate cost); call it only after they agree. Only 16:9 and 9:16 exist: no square or custom sizes.

        Write `prompt` like a film director, in English or the user's language: subject and action, setting,
        camera movement (e.g. slow push-in, tracking shot), lighting and mood, style (realistic, 3D, flat
        animation), and any sound or spoken line (put exact dialogue in quotes). On-screen text is unreliable;
        suggest adding titles in editing software instead.

        :param prompt: Detailed description of the video, written like a shot description.
        :param seconds: Length in whole seconds, 3-15. 0 = default (8 seconds).
        :param aspect_ratio: "16:9" (landscape, default) or "9:16" (portrait, for Reels / Stories / 直式).
        :param resolution: "720p" (default) or "1080p" (sharper, about 50% more expensive).
        :param reference_images: How many of the most recent images in this conversation to use as references
            (0 = none, up to 6). Use 1 to animate or follow the latest uploaded or generated image.
        :param filename: Short file name in the user's language, without extension, e.g. "春節燈籠 8秒".
        :return: JSON with the file name, length and estimated cost.
        """
        emitter = __event_emitter__

        async def status(text: str, done: bool = False):
            if emitter:
                await emitter({"type": "status", "data": {"description": text, "done": done}})

        try:
            from open_webui.models.users import Users

            if __request__ is None or not __user__ or not __user__.get("id"):
                return err("缺少使用者資訊，無法生成影片。")
            user = await Users.get_user_by_id(__user__["id"])
            if not user:
                return err("找不到使用者，無法生成影片。")

            prompt = (prompt or "").strip()
            if not prompt:
                return err("請描述要生成的影片內容。")
            seconds = int(seconds or self.valves.default_seconds)
            seconds = max(3, min(seconds, self.valves.max_seconds, 15))
            aspect_ratio = "9:16" if str(aspect_ratio).replace(" ", "") in ("9:16", "portrait", "直式") else "16:9"
            resolution = "1080p" if str(resolution).lower() == "1080p" and self.valves.allow_1080p else "720p"

            images = []
            n = max(0, min(int(reference_images or 0), MAX_REFERENCE_IMAGES))
            if n:
                images = images_in_messages(__messages__)[-n:]
                if not images:
                    return err("這個對話裡找不到圖片。請先把圖片附在訊息裡，或把 reference_images 設為 0。")
            if images:
                body_input = [{"type": "image", "data": b64, "mime_type": mime} for mime, b64 in images]
                body_input.append({"type": "text", "text": prompt})
            else:
                body_input = prompt

            body = {
                "model": MODEL,
                "input": body_input,
                "response_format": {
                    "type": "video",
                    "duration": f"{seconds}s",
                    "resolution": resolution,
                    "aspect_ratio": aspect_ratio,
                },
            }
            base_url, key = await litellm_connection()
            headers = {"Authorization": f"Bearer {key}", "x-openwebui-user-email": user.email}
            if __chat_id__ and not str(__chat_id__).startswith(("local:", "channel:")):
                headers["x-openwebui-chat-id"] = str(__chat_id__)

            await status(f"影片生成中（{seconds} 秒、{resolution}），通常需要 20 秒到 2 分鐘…")
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=self.valves.timeout_seconds)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(f"{base_url}/v1beta/interactions", headers=headers, json=body) as r:
                    text = await r.text()
                    if r.status != 200:
                        log.warning("[影片生成] LiteLLM %s: %s", r.status, text[:500])
                        detail = text
                        try:
                            detail = json.loads(text).get("error", {}).get("message") or text
                        except Exception:
                            pass
                        await status("影片生成失敗", done=True)
                        return err(f"影片生成失敗：{str(detail)[:300]}")
                    interaction = json.loads(text)
                    cost = r.headers.get("x-litellm-response-cost")

            video, model_text = extract_video(interaction)
            if not video:
                await status("沒有產生影片", done=True)
                reason = model_text or f"狀態：{interaction.get('status')}"
                return err(f"模型沒有產生影片（可能是內容不符合 Google 的使用規範）。{reason[:300]}")

            mime, b64 = video
            data = base64.b64decode(b64)
            try:
                cost_value = round(float(cost), 3) if cost else round(seconds * PRICE_PER_SECOND[resolution], 2)
            except ValueError:
                cost_value = round(seconds * PRICE_PER_SECOND[resolution], 2)
            name = clean_filename(filename or "影片")
            result = await save_video(
                name, data, mime or "video/mp4", __request__, user, emitter, __chat_id__, __message_id__,
                {"seconds": seconds, "resolution": resolution, "aspect_ratio": aspect_ratio,
                 "reference_images": len(images), "cost_usd": cost_value,
                 **({"model_note": model_text[:300]} if model_text else {})},
            )
            await status(f"影片完成（約 ${cost_value}）", done=True)
            return result
        except asyncio.TimeoutError:
            await status("影片生成逾時", done=True)
            return err("影片生成超過等候時間，請稍後再試，或把影片改短一點。")
        except Exception as e:
            log.exception("[影片生成] 失敗")
            await status("影片生成失敗", done=True)
            return err(f"影片生成失敗：{e}")
