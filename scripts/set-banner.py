# 首頁輪播公告（2026-12-18）：改 ITEMS 的文字或順序、需要時改 BANNER 的 id（換 id＝已按 × 的同仁會再看到），然後執行：
#   docker compose cp scripts/set-banner.py open-webui:/tmp/set-banner.py
#   docker compose exec -T -w /app/backend -e PYTHONPATH=/app/backend open-webui python /tmp/set-banner.py
# 原理：Open WebUI 的公告只會把多則公告疊在一起，沒有輪播；公告內容經 DOMPurify 後 <style> 會保留，
# 所以用 CSS 動畫讓幾則訊息輪流出現（滑鼠移上去暫停；系統開了「減少動態」就全部一起顯示）。
# DOMPurify 會拿掉 target 屬性，連結會在同一個分頁開。

import asyncio, json, logging, sys, time
logging.disable(logging.CRITICAL)
from open_webui.config import Config

VIDEO = ("https://1shape-my.sharepoint.com/:v:/r/personal/services_e-shape_com_tw/_layouts/15/stream.aspx?id="
         "%2Fpersonal%2Fservices_e-shape_com_tw%2FDocuments%2FAI%20Hub%20%E6%95%99%E5%AD%B8%E5%BD%B1%E7%89%87%2F"
         "%E5%9C%96%E7%89%87%E8%BD%89SVG_%E4%BD%BF%E7%94%A8%E8%AA%AC%E6%98%8E_261217.mp4"
         "&share=cQqFXQGh04P4RZf7EdXEl0kGEgUDda3wskoNZHnZDItyanPFBg")

ITEMS = [
    "新功能 1/4｜圖片轉向量與燙金：附上圖片說「轉成向量檔」，AI 依顏色分圖層描成 SVG，可用 Illustrator 編輯；"
    "說「做燙金模擬，圖形不要改」，只在金色處加上金屬反光。"
    f' <a href="{VIDEO}" target="_blank" rel="noopener noreferrer">▶ 看示範影片</a>',
    "新功能 2/4｜Google Gemini 上線：左上角模型選單可以選 Gemini 4 Hydrogen／Neon／Carbon。"
    "生圖也能用 Google 的 Nano Banana：「＋」→「圖片」右邊的「＞」選 NanoBanana3。",
    "新功能 3/4｜做短影片：每個模型都能做，直接說「幫我做一段 8 秒的直式影片：……」，"
    "3–15 秒、含聲音，影片會出現在對話裡。附上圖片說「讓這張圖動起來」也可以。影片費用較高，請一次說清楚需求。",
    "新功能 4/4｜圖片做成 GIF：附上幾張圖（或用對話裡生成的圖），說「依序做成 GIF，500x500，每張 0.8 秒」，"
    "可加淡入淡出、來回播放、透明背景。要沿用前一張圖，直接說「同一個角色，改成…」即可。",
]

N = len(ITEMS)
SEC = 8  # 每則停留秒數
total = N * SEC
show = 100 / N
spans = "".join(f'<span class="aihub-rot-i" style="animation-delay:{i * SEC}s">{t}</span>' for i, t in enumerate(ITEMS))
css = (
    "<style>"
    ".aihub-rot{display:grid}"
    f".aihub-rot-i{{grid-area:1/1;opacity:0;visibility:hidden;animation:aihub-rot {total}s infinite}}"
    ".aihub-rot:hover .aihub-rot-i{animation-play-state:paused}"
    f"@keyframes aihub-rot{{0%{{opacity:0;visibility:visible}}2%{{opacity:1;visibility:visible}}"
    f"{show - 2:.1f}%{{opacity:1;visibility:visible}}{show:.1f}%{{opacity:0;visibility:hidden}}100%{{opacity:0;visibility:hidden}}}}"
    "@media (prefers-reduced-motion:reduce){.aihub-rot{display:block}"
    ".aihub-rot-i{display:block;opacity:1;visibility:visible;animation:none}}"
    "</style>"
)
content = f'<span class="aihub-rot">{spans}</span>{css}'

BANNER = {
    "id": "aihub-whatsnew-20261218",
    "type": "info",
    "title": "",
    "content": content,
    "dismissible": True,
    "timestamp": int(time.time()),
}


async def main():
    old = await Config.get("ui.banners") or []
    print("before", json.dumps([b.get("id") for b in old], ensure_ascii=False))
    await Config.upsert({"ui.banners": [BANNER]})
    now = await Config.get("ui.banners")
    print("banners", [b["id"] for b in now], "chars", len(now[0]["content"]))


asyncio.run(main())
