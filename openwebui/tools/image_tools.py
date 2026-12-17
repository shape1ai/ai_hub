"""
title: 圖片處理（轉向量、燙金模擬）
author: AI Hub
version: 1.0.0
description: 把對話裡的圖片描成分色圖層的 SVG 向量檔，或在不改動任何圖形的前提下加上燙金反光與紙張質感。只處理本人在這個對話上傳或生成的圖片。
"""

# 安裝／更新：powershell -ExecutionPolicy Bypass -File .\scripts\install-tool.ps1 -Tool image_tools
# 這支工具只做固定的影像處理（OpenCV、Pillow、numpy 都是 Open WebUI 映像內建的），不執行 AI 給的程式碼、不連外網。
#   - 圖片來源：工具收到的對話訊息（__messages__）。Open WebUI 送出前已把圖片轉成 base64，所以不用讀主機上的檔案。
#   - 轉向量：分色（k-means）→ 每個顏色一個圖層 → OpenCV 找輪廓（含挖空）→ 平滑曲線 → SVG。適合平面設計，不適合照片。
#   - 燙金模擬：找出金色區域，只在那些像素上加反光、斜面光影與細紋，其他像素不動；同一張圖每次結果一樣。
# 結果存在 Open WebUI 的檔案區（擁有者＝同仁），和「產生檔案」工具一樣會出現在回覆裡。

import asyncio
import base64
import io
import json
import logging
import re

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

MAX_PIXELS = 40_000_000  # 約 6300×6300
WORK_SIDE = 2400  # 轉向量時的工作解析度（長邊）
DEFAULT_NAME = "AI Hub 圖片"


def err(message: str) -> str:
    return json.dumps({"error": message}, ensure_ascii=False)


def clean_filename(name: str, ext: str) -> str:
    name = (name or "").strip().replace("\\", "/").split("/")[-1]
    name = re.sub(r"\.(png|jpe?g|webp|gif|svg)$", "", name, flags=re.IGNORECASE)
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "", name).strip(" .")
    name = re.sub(r"\s+", " ", name)[:80].strip(" .")
    return f"{name or DEFAULT_NAME}.{ext}"


# ---------------------------------------------------------------- 找圖片

_DATA_URL = re.compile(r"^data:image/[a-zA-Z0-9.+-]+;base64,(.*)$", re.DOTALL)


def images_in_messages(messages) -> list[bytes]:
    """依出現順序回傳對話裡所有圖片（使用者上傳的與 AI 生成後附回的）。"""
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
                try:
                    found.append(base64.b64decode(m.group(1)))
                except Exception:
                    pass
    return found


def pick_image(messages, which: int):
    from PIL import Image, ImageOps

    images = images_in_messages(messages)
    if not images:
        raise ValueError("這個對話裡找不到圖片。請先把圖片附在訊息裡（拖進輸入框或按「＋」→「上傳檔案」）。")
    index = which if which < 0 else which - 1
    if not -len(images) <= index < len(images):
        raise ValueError(f"對話裡只有 {len(images)} 張圖片。")
    im = Image.open(io.BytesIO(images[index]))
    if im.width * im.height > MAX_PIXELS:
        raise ValueError("圖片太大（超過約 4,000 萬像素），請縮小後再傳。")
    return ImageOps.exif_transpose(im), len(images)


# ---------------------------------------------------------------- 轉向量

DETAIL = {  # 最小面積（工作解析度的比例）、簡化程度（像素）
    "low": (0.0004, 2.2),
    "medium": (0.00008, 1.2),
    "high": (0.00002, 0.6),
}


def _hex(rgb) -> str:
    return "#%02X%02X%02X" % tuple(int(round(c)) for c in rgb)


def _auto_colors(lab, max_colors: int) -> int:
    import numpy as np

    q = (lab // 12).astype(np.int32)
    keys = q[:, 0] * 10000 + q[:, 1] * 100 + q[:, 2]
    _, counts = np.unique(keys, return_counts=True)
    share = np.sort(counts)[::-1] / keys.size
    k = int((share > 0.0015).sum())
    return max(2, min(max_colors, k))


def _smooth_path(points, scale: float) -> str:
    """把多邊形轉成平滑的二次貝茲曲線（以邊的中點為錨點）。"""
    n = len(points)
    if n < 3:
        return ""
    p = [(x * scale, y * scale) for x, y in points]
    mid = [((p[i][0] + p[(i + 1) % n][0]) / 2, (p[i][1] + p[(i + 1) % n][1]) / 2) for i in range(n)]
    d = [f"M{mid[-1][0]:.1f} {mid[-1][1]:.1f}"]
    for i in range(n):
        d.append(f"Q{p[i][0]:.1f} {p[i][1]:.1f} {mid[i][0]:.1f} {mid[i][1]:.1f}")
    d.append("Z")
    return "".join(d)


def trace_to_svg(im, colors: int, detail: str):
    import cv2
    import numpy as np

    has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    rgba = np.array(im.convert("RGBA"))
    H, W = rgba.shape[:2]
    scale = 1.0
    if max(H, W) > WORK_SIDE:
        scale = max(H, W) / WORK_SIDE
        rgba = cv2.resize(rgba, (round(W / scale), round(H / scale)), interpolation=cv2.INTER_AREA)
    h, w = rgba.shape[:2]
    rgb = cv2.bilateralFilter(rgba[:, :, :3], 7, 40, 7)  # 去掉反鋸齒雜點，保留邊緣
    alpha = rgba[:, :, 3] > 127 if has_alpha else np.ones((h, w), bool)

    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).reshape(-1, 3).astype(np.float32)
    lab_fg = lab[alpha.reshape(-1)]
    if lab_fg.size == 0:
        raise ValueError("圖片是全透明的。")
    k = colors if colors and colors >= 2 else _auto_colors(lab_fg, 8)
    k = max(2, min(12, k))
    sample = lab_fg[np.random.default_rng(0).choice(len(lab_fg), min(len(lab_fg), 200_000), replace=False)]
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 40, 0.5)
    cv2.setRNGSeed(0)
    _, _, centers = cv2.kmeans(sample, k, None, criteria, 4, cv2.KMEANS_PP_CENTERS)
    labels = np.empty(len(lab), np.int32)
    for start in range(0, len(lab), 400_000):  # 分段，避免一次佔用太多記憶體
        chunk = lab[start : start + 400_000]
        labels[start : start + len(chunk)] = ((chunk[:, None, :] - centers[None, :, :]) ** 2).sum(-1).argmin(1)
    labels = labels.reshape(h, w)
    labels[~alpha] = -1

    centers_rgb = cv2.cvtColor(centers.reshape(1, -1, 3).astype(np.uint8), cv2.COLOR_LAB2RGB).reshape(-1, 3)
    counts = np.array([(labels == i).sum() for i in range(k)])
    border = np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])
    bg = None
    if not has_alpha:
        border_counts = np.array([(border == i).sum() for i in range(k)])
        bg = int(border_counts.argmax())

    min_area_ratio, eps = DETAIL.get(detail, DETAIL["medium"])
    min_area = max(4.0, min_area_ratio * h * w)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    layers = []
    order = sorted(range(k), key=lambda i: -counts[i])
    for i in order:
        if i == bg or counts[i] == 0:
            continue
        mask = (labels == i).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        if hierarchy is None:
            continue
        hierarchy = hierarchy[0]
        paths = []
        for ci, c in enumerate(contours):
            if hierarchy[ci][3] != -1:  # 挖空由外框帶出
                continue
            if cv2.contourArea(c) < min_area:
                continue
            parts = []
            for cc in [c] + [contours[j] for j in range(len(contours)) if hierarchy[j][3] == ci]:
                if cc is not c and cv2.contourArea(cc) < min_area:
                    continue
                approx = cv2.approxPolyDP(cc, eps, True).reshape(-1, 2)
                seg = _smooth_path(approx.tolist(), scale)
                if seg:
                    parts.append(seg)
            if parts:
                paths.append("".join(parts))
        if paths:
            layers.append((_hex(centers_rgb[i]), paths, int(counts[i])))

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
    ]
    if bg is not None:
        out.append(f'<g id="背景 {_hex(centers_rgb[bg])}"><rect width="{W}" height="{H}" fill="{_hex(centers_rgb[bg])}"/></g>')
    for n, (color, paths, _) in enumerate(layers, 1):
        out.append(f'<g id="色塊{n} {color}" fill="{color}" fill-rule="evenodd">')
        out.extend(f'<path d="{d}"/>' for d in paths)
        out.append("</g>")
    out.append("</svg>")
    info = {
        "size_px": [W, H],
        "colors": k,
        "background": _hex(centers_rgb[bg]) if bg is not None else "透明",
        "layers": [{"name": f"色塊{n} {c}", "shapes": len(p)} for n, (c, p, _) in enumerate(layers, 1)],
    }
    return "\n".join(out).encode("utf-8"), info


# ---------------------------------------------------------------- 燙金模擬

def _parse_hex(value: str):
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", (value or "").strip())
    if not m:
        return None
    v = m.group(1)
    return tuple(int(v[i : i + 2], 16) for i in (0, 2, 4))


def foil_mask(rgb, foil_color):
    import cv2
    import numpy as np

    if foil_color is not None:
        lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
        target = cv2.cvtColor(np.uint8([[foil_color]]), cv2.COLOR_RGB2LAB).astype(np.float32)[0, 0]
        mask = np.sqrt(((lab - target) ** 2).sum(-1)) < 28
    else:
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)  # H: 0-180
        hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        mask = (hue >= 12) & (hue <= 35) & (sat >= 60) & (val >= 110)
    return mask


def foil_render(im, foil_color, strength: float, paper: bool):
    import cv2
    import numpy as np

    rgba = np.array(im.convert("RGBA"))
    rgb = rgba[:, :, :3].copy()
    H, W = rgb.shape[:2]
    mask = foil_mask(rgb, foil_color)
    if mask.sum() < 50:
        raise ValueError("找不到金色區域。請告訴我燙金的顏色（例如 #C9A35B），或確認圖片裡有金色圖形。")
    m8 = mask.astype(np.uint8) * 255
    soft = cv2.GaussianBlur(m8, (0, 0), 0.8).astype(np.float32) / 255.0

    s = max(0.2, min(2.0, strength))
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    diag = (xx / W * 0.65 + yy / H * 0.35)
    # 金箔反光：幾道柔和的斜向亮帶
    sheen = (0.5 + 0.5 * np.sin(diag * np.pi * 5.0 + 0.6)) ** 3 * 0.55 + (0.5 + 0.5 * np.sin(diag * np.pi * 13.0)) ** 6 * 0.25
    # 斜面：以圖形邊緣到內部的距離做左上亮、右下暗
    dist = cv2.distanceTransform(m8, cv2.DIST_L2, 5)
    edge = np.clip(1.0 - dist / max(2.0, min(H, W) * 0.006), 0, 1)
    gx = cv2.Sobel(dist, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(dist, cv2.CV_32F, 0, 1, ksize=3)
    bevel = np.clip((gx + gy) * 0.35, -1, 1) * edge
    # 金屬細紋（固定亂數種子，同一張圖每次一樣）
    grain = np.random.default_rng(7).normal(0, 1, (H, W)).astype(np.float32)
    grain = cv2.GaussianBlur(grain, (0, 0), 0.6) * 0.035

    base = rgb.astype(np.float32) / 255.0
    lum = 0.82 + sheen * 0.55 * s + bevel * 0.18 * s + grain * s
    foil = np.clip(base * lum[..., None] + (sheen[..., None] ** 2) * np.array([0.10, 0.08, 0.04]) * s, 0, 1)
    out = base * (1 - soft[..., None]) + foil * soft[..., None]

    if paper:  # 紙張細紋：只在非金色區域，很輕
        fiber = np.random.default_rng(11).normal(0, 1, (H, W)).astype(np.float32)
        fiber = cv2.GaussianBlur(fiber, (0, 0), 1.2) * 0.018
        out = out + (fiber * (1 - soft))[..., None]
        # 燙金壓在紙上的微小陰影（右下 1px）
        shadow = np.roll(np.roll(soft, 1, 0), 1, 1) * (1 - soft) * 0.12
        out = out * (1 - shadow[..., None])

    result = (np.clip(out, 0, 1) * 255).round().astype(np.uint8)
    if im.mode in ("RGBA", "LA"):
        result = np.dstack([result, rgba[:, :, 3]])
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(result).save(buf, format="PNG", optimize=True)
    return buf.getvalue(), {"size_px": [W, H], "foil_pixels_percent": round(float(mask.mean()) * 100, 1)}


# ---------------------------------------------------------------- 存檔（同「產生檔案」工具）

async def save_file(name, data: bytes, content_type: str, request, user_info, emitter, chat_id, message_id, extra=None):
    try:
        from fastapi import UploadFile
        from starlette.datastructures import Headers

        from open_webui.models.chats import Chats
        from open_webui.models.users import Users
        from open_webui.routers.files import upload_file_handler
    except Exception as e:
        log.exception("[圖片處理] 載入 Open WebUI 模組失敗")
        return err(f"圖片處理暫時無法使用：{e}")

    if request is None or not user_info or not user_info.get("id"):
        return err("缺少使用者資訊，無法存檔。")
    user = await Users.get_user_by_id(user_info["id"])
    if not user:
        return err("找不到使用者，無法存檔。")

    saved_chat = bool(chat_id) and not str(chat_id).startswith(("local:", "channel:"))
    metadata = {"source": "aihub_image_tools"}
    if saved_chat and message_id:
        metadata.update({"chat_id": chat_id, "message_id": message_id})
    try:
        upload = UploadFile(file=io.BytesIO(data), filename=name, headers=Headers({"content-type": content_type}))
        item = await upload_file_handler(request, file=upload, metadata=metadata, process=False, user=user)
        if saved_chat and message_id:
            await Chats.insert_chat_files(chat_id=chat_id, message_id=message_id, file_ids=[item.id], user_id=user.id)
    except Exception as e:
        log.exception("[圖片處理] 存檔失敗")
        return err(f"存檔失敗：{e}")

    url = f"/api/v1/files/{item.id}/content"
    entry = {"type": "file", "id": item.id, "url": url, "name": name, "size": len(data), "content_type": content_type}
    files = [{"type": "image", "url": url}, entry]
    if saved_chat and message_id:
        try:
            saved = await Chats.add_message_files_by_id_and_message_id(chat_id, message_id, list(files))
            if saved:
                files = saved
        except Exception:
            log.exception("[圖片處理] 檔案已存好，但寫入對話紀錄失敗")
    result = {"status": "success", "filename": name, "size_bytes": len(data), **(extra or {})}
    if emitter:
        await emitter({"type": "chat:message:files", "data": {"files": files}})
        result["message"] = ("The preview and file are already shown in the chat; the user clicks the file name to "
                             "download. Briefly describe the result. Do not write a link.")
    else:
        result["url"] = url
    return json.dumps(result, ensure_ascii=False)


class Tools:
    class Valves(BaseModel):
        max_colors: int = Field(default=12, description="轉向量時最多幾個顏色")

    def __init__(self):
        self.valves = self.Valves()

    async def trace_image_to_svg(
        self,
        filename: str = "",
        colors: int = 0,
        detail: str = "medium",
        image: int = -1,
        __messages__: list = None,
        __request__=None,
        __user__: dict = None,
        __event_emitter__=None,
        __chat_id__: str = None,
        __message_id__: str = None,
    ) -> str:
        """
        Trace an image in this conversation into an editable SVG vector file (one layer per colour), like Illustrator's
        Image Trace. Use when the user asks to vectorize / trace / 轉向量 / 描成向量 / 變成可編輯的向量檔 an uploaded or
        generated image. Works best on flat artwork (logos, letters, illustrations, red-envelope designs); photos and
        gradients become many small shapes. The result keeps the original pixel size; colours are merged into `colors`
        flat colours. Fine details may need cleanup in Illustrator before print. Do not use create_svg_file for this.

        :param filename: Short file name in the user's language, without extension, e.g. "SAWC 紅包 向量".
        :param colors: Number of flat colours including the background (2-12). 0 = decide automatically.
        :param detail: "low" (smooth, fewest points), "medium" (default) or "high" (keeps small details).
        :param image: Which image in the conversation: -1 = the latest (default), 1 = the first, 2 = the second...
        :return: JSON with the file name and the layers.
        """
        try:
            im, total = pick_image(__messages__, int(image or -1))
            colors = min(int(colors or 0), self.valves.max_colors)
            data, info = await asyncio.to_thread(trace_to_svg, im, colors, (detail or "medium").lower())
        except ValueError as e:
            return err(str(e))
        except Exception as e:
            log.exception("[圖片處理] 轉向量失敗")
            return err(f"轉向量失敗：{e}")
        return await save_file(
            clean_filename(filename or "向量圖", "svg"), data, "image/svg+xml",
            __request__, __user__, __event_emitter__, __chat_id__, __message_id__, extra=info,
        )

    async def render_foil_mockup(
        self,
        filename: str = "",
        foil_color: str = "",
        strength: float = 1.0,
        paper_texture: bool = True,
        image: int = -1,
        __messages__: list = None,
        __request__=None,
        __user__: dict = None,
        __event_emitter__=None,
        __chat_id__: str = None,
        __message_id__: str = None,
    ) -> str:
        """
        Make a gold-foil (燙金) mockup of an image in this conversation WITHOUT changing any shape, text or layout:
        only the gold areas get metallic sheen, bevel lighting and fine grain; the rest gets an optional light paper
        texture. The same image always gives the same lighting. Use when the user wants a 燙金模擬 / foil effect and asks
        to keep the design exactly as is (不要改任何細節). Use image generation instead only when they want a new
        photographic scene (e.g. the envelope on a table).

        :param filename: Short file name in the user's language, without extension, e.g. "SAWC 紅包 燙金模擬".
        :param foil_color: Hex colour of the foil areas, e.g. "#C9A35B". Empty = detect gold automatically.
        :param strength: Strength of the shine, 0.2-2.0 (default 1.0).
        :param paper_texture: Add a subtle paper texture outside the foil (default true).
        :param image: Which image in the conversation: -1 = the latest (default), 1 = the first, 2 = the second...
        :return: JSON with the file name.
        """
        color = None
        if foil_color:
            color = _parse_hex(foil_color)
            if color is None:
                return err("foil_color 要是像 #C9A35B 這樣的色碼。")
        try:
            im, total = pick_image(__messages__, int(image or -1))
            data, info = await asyncio.to_thread(foil_render, im, color, float(strength or 1.0), bool(paper_texture))
        except ValueError as e:
            return err(str(e))
        except Exception as e:
            log.exception("[圖片處理] 燙金模擬失敗")
            return err(f"燙金模擬失敗：{e}")
        return await save_file(
            clean_filename(filename or "燙金模擬", "png"), data, "image/png",
            __request__, __user__, __event_emitter__, __chat_id__, __message_id__, extra=info,
        )
