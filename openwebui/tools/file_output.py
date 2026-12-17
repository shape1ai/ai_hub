"""
title: 產生檔案（TXT／Markdown／Word／Excel／SVG）
author: AI Hub
version: 1.2.0
description: 讓 AI 把內容存成 .txt、.md、Word（.docx）、Excel（.xlsx）或 SVG 向量檔，回覆裡會出現檔案，點檔名即可下載。只有本人（與管理者）下載得到。
"""

# 安裝／更新：powershell -ExecutionPolicy Bypass -File .\scripts\install-tool.ps1
# 這支工具只做一件事：把 AI 給的內容存成檔案。不執行 AI 給的程式碼、不連外網。
#   - Word：用容器內的 pandoc 把 Markdown 轉成 .docx。轉檔前先拿掉圖片與原始區塊，所以不會讀主機檔案、
#     不會連網路（AI 寫的圖片連結不會被抓進檔案），再用 python-docx 設定中文字型與表格框線。
#   - Excel：用 openpyxl 依 AI 給的表格資料建立 .xlsx（標題列粗體、凍結、篩選、自動欄寬）。
#   - SVG：AI 直接寫的向量圖。存檔前用 lxml 解析並清掉 script、事件屬性、外部連結與外部圖片，
#     不讀任何檔案或網址；對話裡同時顯示一張預覽圖（瀏覽器用 <img> 顯示 SVG 不會執行程式）。
# 檔案存在 Open WebUI 自己的檔案區（和同仁上傳的附件同一個地方），每日備份會一起備份。

import asyncio
import io
import json
import logging
import os
import re
import subprocess
import tempfile
import unicodedata

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

TEXT_FORMATS = {
    "md": ("md", "text/markdown"),
    "markdown": ("md", "text/markdown"),
    "txt": ("txt", "text/plain"),
    "text": ("txt", "text/plain"),
}
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SVG_TYPE = "image/svg+xml"
MAX_SVG_ELEMENTS = 100000
DEFAULT_NAME = "AI Hub 檔案"
PREVIEW_CHARS = 20000  # 文字檔點開時的預覽內容（存在對話裡），超過的部分只在下載的檔案裡
CJK_FONT = "微軟正黑體"  # Windows 內建；Word 檔的中文字型
MAX_SHEETS = 20
MAX_CELLS = 200000
NOT_SUPPORTED = "目前可以產生 .md、.txt、Word（.docx）、Excel（.xlsx）、SVG 向量檔。PowerPoint 和 PDF 還不支援（PDF 可以請使用者在 Word 另存成 PDF）。"
_REFERENCE_DOCX = None


def err(message: str) -> str:
    return json.dumps({"error": message}, ensure_ascii=False)


def clean_filename(name: str, ext: str) -> str:
    name = (name or "").strip()
    name = name.replace("\\", "/").split("/")[-1]  # 不允許路徑
    name = re.sub(r"\.(md|markdown|txt|text|docx?|xlsx?|csv|svg)$", "", name, flags=re.IGNORECASE)
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "", name).strip(" .")
    name = re.sub(r"\s+", " ", name)[:80].strip(" .")
    return f"{name or DEFAULT_NAME}.{ext}"


# ---------------------------------------------------------------- SVG

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
_SVG_DROP = {"script", "foreignObject", "iframe", "object", "embed", "audio", "video", "canvas",
             "animate", "animateMotion", "animateTransform", "set", "discard", "handler", "listener"}
_SAFE_DATA_IMAGE = re.compile(r"^data:image/(png|jpe?g|gif|webp);base64,[A-Za-z0-9+/=\s]+$", re.IGNORECASE)
_CSS_URL = re.compile(r"url\(\s*(['\"]?)(?!#)[^)]*\1\s*\)", re.IGNORECASE)


def _local(name) -> str:
    return name.split("}", 1)[-1] if isinstance(name, str) else ""


def _safe_href(value: str) -> bool:
    value = (value or "").strip()
    return value.startswith("#") or bool(_SAFE_DATA_IMAGE.match(value))


def sanitize_svg(svg: str):
    """解析 AI 寫的 SVG，拿掉會執行程式或讀外部資源的部分。回傳 (bytes, 說明 dict)。格式不對時丟 ValueError。"""
    from lxml import etree

    text = svg.strip()
    fence = re.match(r"^```[a-zA-Z]*\s*\n(.*?)\n?```$", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.IGNORECASE):
        raise ValueError("SVG 裡不能有 <!DOCTYPE> 或 <!ENTITY>，請拿掉再試一次。")
    text = re.sub(r"^<\?xml[^>]*\?>\s*", "", text)
    start = text.find("<svg")
    if start < 0:
        raise ValueError("找不到 <svg> 開頭，請給完整的 SVG 原始碼。")
    text = text[start:]
    head_end = text.find(">")
    if 'xmlns="' not in text[:head_end] and "xmlns='" not in text[:head_end]:
        text = text.replace("<svg", f'<svg xmlns="{SVG_NS}"', 1)
    if "xlink:" in text and "xmlns:xlink" not in text[: text.find(">")]:
        text = text.replace("<svg", f'<svg xmlns:xlink="{XLINK_NS}"', 1)

    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                             remove_comments=True, remove_pis=True)
    try:
        root = etree.fromstring(text.encode("utf-8"), parser)
    except etree.XMLSyntaxError as e:
        raise ValueError(f"SVG 格式有誤（{e}），請修正後再試一次。")
    if _local(root.tag) != "svg":
        raise ValueError("最外層必須是 <svg>。")

    removed = 0
    for el in list(root.iter()):
        if el is root:
            continue
        if not isinstance(el.tag, str) or _local(el.tag) in _SVG_DROP:
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)
                removed += 1
    count = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        count += 1
        for attr in list(el.attrib):
            name = _local(attr)
            value = el.attrib[attr]
            if name.lower().startswith("on") or (name == "href" and not _safe_href(value)):
                del el.attrib[attr]
                removed += 1
            elif name == "style" and _CSS_URL.search(value):
                el.attrib[attr] = _CSS_URL.sub("none", value)
            elif isinstance(value, str) and re.search(r"javascript:", value, re.IGNORECASE):
                del el.attrib[attr]
                removed += 1
        if _local(el.tag) == "style" and el.text:
            el.text = _CSS_URL.sub("none", re.sub(r"@import[^;]*;?", "", el.text, flags=re.IGNORECASE))
    if count > MAX_SVG_ELEMENTS:
        raise ValueError(f"圖形元素超過 {MAX_SVG_ELEMENTS} 個，請簡化或拆成幾個檔案。")
    if not root.get("viewBox") and not (root.get("width") and root.get("height")):
        raise ValueError("請在 <svg> 加上 viewBox（例如 viewBox=\"0 0 900 1800\"），否則開啟時大小不確定。")

    data = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    info = {"elements": count, "width": root.get("width"), "height": root.get("height"),
            "viewBox": root.get("viewBox"), "removed_unsafe_parts": removed,
            "layers": [g.get("id") for g in root if _local(g.tag) == "g" and g.get("id")][:30]}
    return data, info


# ---------------------------------------------------------------- Word

def _set_cjk_font(rpr_parent, qn, OxmlElement):
    """在 rPr 的 rFonts 設中文字型，並拿掉會蓋過它的佈景主題字型。"""
    rpr = rpr_parent.find(qn("w:rPr"))
    if rpr is None:
        rpr = OxmlElement("w:rPr")
        rpr_parent.insert(0, rpr)
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    fonts.set(qn("w:eastAsia"), CJK_FONT)
    for attr in ("w:eastAsiaTheme",):
        if fonts.get(qn(attr)) is not None:
            del fonts.attrib[qn(attr)]


def _reference_docx() -> str:
    """pandoc 預設範本 + 中文字型，只在第一次用時建立。"""
    global _REFERENCE_DOCX
    if _REFERENCE_DOCX and os.path.exists(_REFERENCE_DOCX):
        return _REFERENCE_DOCX
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    raw = subprocess.run(
        ["pandoc", "--print-default-data-file", "reference.docx"], capture_output=True, timeout=60, check=True
    ).stdout
    doc = Document(io.BytesIO(raw))
    styles = doc.styles.element
    defaults = styles.find(qn("w:docDefaults"))
    if defaults is not None:
        rpr_default = defaults.find(qn("w:rPrDefault"))
        if rpr_default is not None:
            _set_cjk_font(rpr_default, qn, OxmlElement)
    for style in styles.findall(qn("w:style")):
        if style.get(qn("w:type")) in ("paragraph", "character", "table"):
            _set_cjk_font(style, qn, OxmlElement)
    fd, path = tempfile.mkstemp(prefix="aihub_ref_", suffix=".docx")
    os.close(fd)
    doc.save(path)
    _REFERENCE_DOCX = path
    return path


def _add_table_borders(data: bytes) -> bytes:
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    doc = Document(io.BytesIO(data))
    if not doc.tables:
        return data
    for table in doc.tables:
        tbl_pr = table._tbl.tblPr
        old = tbl_pr.find(qn("w:tblBorders"))
        if old is not None:
            tbl_pr.remove(old)
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), "4")
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), "999999")
            borders.append(el)
        tbl_pr.append(borders)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _strip_unsafe(node):
    """拿掉圖片（換成替代文字）和原始 XML／HTML 區塊，pandoc 輸出 Word 時就不會去讀任何檔案或網址。"""
    if isinstance(node, list):
        out = []
        for child in node:
            if isinstance(child, dict) and child.get("t") == "Image":
                out.extend(_strip_unsafe(child["c"][1]))  # 替代文字
            elif isinstance(child, dict) and child.get("t") in ("RawInline", "RawBlock"):
                continue
            else:
                out.append(_strip_unsafe(child))
        return out
    if isinstance(node, dict):
        return {k: _strip_unsafe(v) for k, v in node.items()}
    return node


def _pandoc(args, data: bytes) -> bytes:
    result = subprocess.run(["pandoc", *args], input=data, capture_output=True, timeout=120)
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError((result.stderr or b"").decode("utf-8", "replace")[:500] or "pandoc 轉檔失敗")
    return result.stdout


def markdown_to_docx(markdown: str) -> bytes:
    # 1) 讀 Markdown（--sandbox：讀取階段不碰檔案與網路）  2) 拿掉圖片與原始區塊
    # 3) 轉成 Word（此版 pandoc 的 --sandbox 輸出 docx 會失敗，所以靠第 2 步確保不讀任何外部資源）
    ast = json.loads(_pandoc(["--sandbox", "-f", "markdown", "-t", "json"], markdown.encode("utf-8")))
    ast["blocks"] = _strip_unsafe(ast.get("blocks", []))
    ast["meta"] = {}
    ref = _reference_docx()
    docx = _pandoc(["-f", "json", "-t", "docx", f"--reference-doc={ref}", "-o", "-"],
                   json.dumps(ast, ensure_ascii=False).encode("utf-8"))
    return _add_table_borders(docx)


# ---------------------------------------------------------------- Excel

_INT = re.compile(r"^-?(0|[1-9]\d{0,14})$")
_DEC = re.compile(r"^-?(0|[1-9]\d{0,14})\.\d+$")
_THOUSANDS = re.compile(r"^-?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$")
_PERCENT = re.compile(r"^-?\d+(\.\d+)?%$")


def _cell_value(value):
    """回傳 (值, 數字格式)。純數字字串轉成數字，0 開頭的（電話、編號）維持文字。"""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return value, None
    if isinstance(value, (int, float)):
        return value, None
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False), None
    s = str(value).strip()
    if s == "":
        return None, None
    if s.startswith("="):
        return s, None  # 公式，Excel 開啟時計算
    if _INT.match(s):
        return int(s), None
    if _DEC.match(s):
        return float(s), None
    if _THOUSANDS.match(s):
        n = float(s.replace(",", ""))
        return (int(n) if n.is_integer() and "." not in s else n), "#,##0" if "." not in s else "#,##0.00"
    if _PERCENT.match(s):
        return float(s[:-1]) / 100, "0%" if "." not in s else "0.0%"
    return str(value), None


def _display_width(value) -> int:
    s = str(value) if value is not None else ""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


def _sheet_title(name, index: int, used: set) -> str:
    title = re.sub(r"[\[\]:*?/\\]", "", str(name or "")).strip().strip("'")[:31] or f"工作表{index}"
    base, n = title, 2
    while title.lower() in used:
        suffix = f"({n})"
        title = base[: 31 - len(suffix)] + suffix
        n += 1
    used.add(title.lower())
    return title


def sheets_to_xlsx(sheets) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    used = set()
    total = 0
    for i, sheet in enumerate(sheets, start=1):
        if not isinstance(sheet, dict):
            raise ValueError("每個工作表要是 {\"name\": ..., \"rows\": [[...], ...]}")
        rows = sheet.get("rows") or []
        if not isinstance(rows, list):
            raise ValueError(f"工作表 {i} 的 rows 要是二維陣列")
        ws = wb.create_sheet(_sheet_title(sheet.get("name"), i, used))
        widths = {}
        for r, row in enumerate(rows, start=1):
            if not isinstance(row, list):
                row = [row]
            total += len(row)
            if total > MAX_CELLS:
                raise ValueError(f"儲存格超過 {MAX_CELLS} 格，請拆成幾個檔案")
            for c, raw in enumerate(row, start=1):
                value, fmt = _cell_value(raw)
                cell = ws.cell(row=r, column=c, value=value)
                if fmt:
                    cell.number_format = fmt
                if r == 1:
                    cell.font = Font(bold=True)
                    cell.fill = PatternFill("solid", fgColor="EEEEEE")
                    cell.alignment = Alignment(vertical="center")
                widths[c] = max(widths.get(c, 0), _display_width(raw))
        for c, w in widths.items():
            ws.column_dimensions[get_column_letter(c)].width = max(8, min(60, w + 2))
        if len(rows) >= 2 and ws.max_column >= 1:
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
    if not wb.worksheets:
        raise ValueError("沒有任何工作表")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ---------------------------------------------------------------- 存檔（共用）

async def save_file(name, data: bytes, content_type: str, preview, request, user_info, emitter, chat_id, message_id,
                    image_preview: bool = False, extra_result: dict | None = None):
    try:
        from fastapi import UploadFile
        from starlette.datastructures import Headers

        from open_webui.models.chats import Chats
        from open_webui.models.users import Users
        from open_webui.routers.files import upload_file_handler
    except Exception as e:  # 版本不相容時讓 AI 說清楚，而不是整個回覆出錯
        log.exception("[產生檔案] 載入 Open WebUI 模組失敗")
        return err(f"檔案功能暫時無法使用：{e}")

    if request is None or not user_info or not user_info.get("id"):
        return err("缺少使用者資訊，無法存檔。")
    user = await Users.get_user_by_id(user_info["id"])
    if not user:
        return err("找不到使用者，無法存檔。")

    saved_chat = bool(chat_id) and not str(chat_id).startswith(("local:", "channel:"))
    metadata = {"source": "aihub_file_output"}
    if saved_chat and message_id:
        metadata.update({"chat_id": chat_id, "message_id": message_id})
    header_type = f"{content_type}; charset=utf-8" if content_type.startswith("text/") else content_type
    try:
        upload = UploadFile(file=io.BytesIO(data), filename=name, headers=Headers({"content-type": header_type}))
        item = await upload_file_handler(request, file=upload, metadata=metadata, process=False, user=user)
        if saved_chat and message_id:
            await Chats.insert_chat_files(chat_id=chat_id, message_id=message_id, file_ids=[item.id], user_id=user.id)
    except Exception as e:
        log.exception("[產生檔案] 存檔失敗")
        return err(f"存檔失敗：{e}")

    url = f"/api/v1/files/{item.id}/content"
    entry = {"type": "file", "id": item.id, "url": url, "name": name, "size": len(data), "content_type": content_type}
    if preview is not None:
        entry["file"] = {"data": {"content": preview[:PREVIEW_CHARS]}}
    files = [entry]
    if image_preview:
        files = [{"type": "image", "url": url}, entry]
    if saved_chat and message_id:
        try:
            saved = await Chats.add_message_files_by_id_and_message_id(chat_id, message_id, list(files))
            if saved:
                files = saved
        except Exception:
            log.exception("[產生檔案] 檔案已存好，但寫入對話紀錄失敗")

    if emitter:
        await emitter({"type": "chat:message:files", "data": {"files": files}})
        return json.dumps(
            {
                "status": "success",
                "filename": name,
                "size_bytes": len(data),
                **(extra_result or {}),
                "message": "The file is already shown in the chat; the user clicks it to preview and clicks its name "
                "to download. Briefly say what the file contains. Do not paste the content again or write a link.",
            },
            ensure_ascii=False,
        )
    return json.dumps({"status": "success", "filename": name, "url": url}, ensure_ascii=False)


class Tools:
    class Valves(BaseModel):
        max_chars: int = Field(
            default=500000, description="單一檔案的字數上限（避免意外產生超大檔案）"
        )

    def __init__(self):
        self.valves = self.Valves()

    def _check_text(self, content) -> str | None:
        if not isinstance(content, str) or not content.strip():
            return "content 是空的，請把完整內容放進 content 再試一次。"
        if len(content) > self.valves.max_chars:
            return f"內容超過 {self.valves.max_chars} 字的上限，請拆成幾個檔案。"
        return None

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
        Use this ONLY when the user asks for a file, download or export as md/txt (e.g. "做成檔案", "給我 txt", "存成 Markdown").
        For Word use create_word_file; for Excel use create_excel_file; for vector graphics use create_svg_file.
        PowerPoint and PDF are not available yet: say so.
        Put the COMPLETE final text in `content`; it is saved exactly as given.
        After success the file is already shown in the chat: do not paste the full content again and do not write a download link.

        :param filename: Short descriptive file name in the user's language, without folder or extension, e.g. "格上專案會議紀錄 2026-12-09".
        :param content: The full text of the file. Use Markdown syntax for "md"; plain text for "txt".
        :param format: "md" (Markdown, the default) or "txt" (plain text).
        :return: JSON with the saved file's name and size.
        """
        fmt = TEXT_FORMATS.get((format or "md").strip().lower().lstrip("."))
        if not fmt:
            return err(NOT_SUPPORTED + " Word 請用 create_word_file，Excel 請用 create_excel_file。")
        problem = self._check_text(content)
        if problem:
            return err(problem)
        ext, content_type = fmt
        data = content.replace("\r\n", "\n").encode("utf-8")
        return await save_file(
            clean_filename(filename, ext), data, content_type, content,
            __request__, __user__, __event_emitter__, __chat_id__, __message_id__,
        )

    async def create_word_file(
        self,
        filename: str,
        content: str,
        __request__=None,
        __user__: dict = None,
        __event_emitter__=None,
        __chat_id__: str = None,
        __message_id__: str = None,
    ) -> str:
        """
        Create a downloadable Word document (.docx) for the user from Markdown.
        Use this ONLY when the user asks for a Word / docx file (e.g. "做成 Word 檔", "給我 docx", "我要可以編輯的文件").
        Write the COMPLETE document in Markdown: "#" headings, paragraphs, bullet/numbered lists, **bold**, *italic*, and pipe tables.
        A first-level "# " heading at the top works well as the document title. Images and links to files cannot be embedded.
        After success the file is already shown in the chat: do not paste the content again and do not write a download link.

        :param filename: Short descriptive file name in the user's language, without folder or extension, e.g. "格上專案提案大綱".
        :param content: The full document in Markdown.
        :return: JSON with the saved file's name and size.
        """
        problem = self._check_text(content)
        if problem:
            return err(problem)
        try:
            data = await asyncio.to_thread(markdown_to_docx, content.replace("\r\n", "\n"))
        except Exception as e:
            log.exception("[產生檔案] Word 轉檔失敗")
            return err(f"Word 轉檔失敗：{e}")
        return await save_file(
            clean_filename(filename, "docx"), data, DOCX_TYPE, None,
            __request__, __user__, __event_emitter__, __chat_id__, __message_id__,
        )

    async def create_excel_file(
        self,
        filename: str,
        sheets: list[dict],
        __request__=None,
        __user__: dict = None,
        __event_emitter__=None,
        __chat_id__: str = None,
        __message_id__: str = None,
    ) -> str:
        """
        Create a downloadable Excel workbook (.xlsx) for the user.
        Use this ONLY when the user asks for an Excel / xlsx / spreadsheet file (e.g. "做成 Excel", "給我試算表", "匯出成 xlsx").
        `sheets` is a list of worksheets: [{"name": "報價", "rows": [["項目", "數量", "單價", "小計"], ["燈具", 2, 1500, "=B2*C2"]]}].
        The first row of each sheet is the header. Give numbers as numbers (not "1,500 元"); put units in the header instead.
        Cells starting with "=" are Excel formulas (A1 references). Codes with leading zeros (phone, ID) stay text.
        After success the file is already shown in the chat: do not paste the table again and do not write a download link.

        :param filename: Short descriptive file name in the user's language, without folder or extension, e.g. "格上專案預算表".
        :param sheets: List of {"name": sheet name (max 31 chars), "rows": list of rows, each row a list of cell values}.
        :return: JSON with the saved file's name and size.
        """
        if isinstance(sheets, str):
            try:
                sheets = json.loads(sheets)
            except Exception:
                return err("sheets 要是工作表清單，例如 [{\"name\": \"工作表1\", \"rows\": [[\"欄位\"], [1]]}]")
        if isinstance(sheets, dict):
            sheets = [sheets]
        if not isinstance(sheets, list) or not sheets:
            return err("sheets 是空的，請至少給一個工作表與資料。")
        if len(sheets) > MAX_SHEETS:
            return err(f"工作表超過 {MAX_SHEETS} 個，請拆成幾個檔案。")
        try:
            data = await asyncio.to_thread(sheets_to_xlsx, sheets)
        except Exception as e:
            log.exception("[產生檔案] Excel 建立失敗")
            return err(f"Excel 建立失敗：{e}")
        return await save_file(
            clean_filename(filename, "xlsx"), data, XLSX_TYPE, None,
            __request__, __user__, __event_emitter__, __chat_id__, __message_id__,
        )


    async def create_svg_file(
        self,
        filename: str,
        svg: str,
        __request__=None,
        __user__: dict = None,
        __event_emitter__=None,
        __chat_id__: str = None,
        __message_id__: str = None,
    ) -> str:
        """
        Save an SVG vector graphic the user can open and edit in Illustrator, Figma or Inkscape; a preview is shown in the chat.
        Use this when the user asks for a vector file / SVG / 向量檔 / 可編輯的圖 / AI 可以開的檔 (logos, letterforms, line art,
        icons, patterns, layouts, print artwork). You write the SVG code yourself, so it suits shapes you can describe with
        paths, lines and fills. It CANNOT trace or convert an uploaded photo or generated image into vectors: say so and
        suggest Illustrator's Image Trace (影像描圖) for that, or offer to redraw the design from scratch as clean vectors.
        Write a COMPLETE standalone SVG:
          - <svg xmlns="http://www.w3.org/2000/svg" ...> with a viewBox. For print give the physical size too,
            e.g. width="90mm" height="180mm" viewBox="0 0 900 1800" (10 units = 1 mm).
          - Group parts into layers with <g id="背景">, <g id="主視覺">, <g id="文字"> ... (ids become layer names in
            Illustrator). Keep the background its own layer so it can be hidden.
          - Solid hex colours (e.g. #7A1F2B, #C9A35B). Prefer <path> with clean curves; avoid thousands of tiny elements.
          - Letters and logos that must look exact should be drawn as paths. If you use <text>, the viewer needs the font
            installed; mention that it should be converted to outlines (建立外框) before printing.
          - No scripts, external links or external images (they are removed).
        After success the preview and file are already shown in the chat: do not paste the SVG code or write a link;
        briefly list the layers and what can be edited.

        :param filename: Short descriptive file name in the user's language, without extension, e.g. "SAWC 羊年紅包 S".
        :param svg: The complete SVG source code.
        :return: JSON with the saved file's name, size and layers.
        """
        problem = self._check_text(svg)
        if problem:
            return err(problem.replace("content", "svg"))
        try:
            data, info = await asyncio.to_thread(sanitize_svg, svg)
        except ValueError as e:
            return err(str(e))
        except Exception as e:
            log.exception("[產生檔案] SVG 處理失敗")
            return err(f"SVG 處理失敗：{e}")
        return await save_file(
            clean_filename(filename, "svg"), data, SVG_TYPE, None,
            __request__, __user__, __event_emitter__, __chat_id__, __message_id__,
            image_preview=True, extra_result=info,
        )
