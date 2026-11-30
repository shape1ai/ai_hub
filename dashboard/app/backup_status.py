"""備份狀態提醒（只給管理者看）。

主機上的 scripts/backup.ps1 每次跑完會把結果寫進 /data/backup-status.json；
這裡只讀那個檔案，判斷要不要在總覽頁提醒。沒有那個檔案就不顯示任何東西。
"""

import json
import os
from datetime import datetime, timezone

from .store import DATA_DIR

STATUS_PATH = os.path.join(DATA_DIR, "backup-status.json")
MAX_AGE_DAYS = 2  # 每天備份一次；超過兩天沒有新的就提醒


def _age_days(value, now):
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (now - t).total_seconds() / 86400


def notices() -> list[str]:
    try:
        with open(STATUS_PATH, encoding="utf-8-sig") as f:
            s = json.load(f)
    except (OSError, ValueError):
        return []
    now = datetime.now(timezone.utc)
    out = []

    if s.get("local_error"):
        out.append(f"最近一次備份失敗：{s['local_error']}")
    local_age = _age_days(s.get("local_ok_at"), now)
    if local_age is None or local_age > MAX_AGE_DAYS:
        days = "很多" if local_age is None else int(local_age)
        out.append(f"已經 {days} 天沒有成功的備份。請確認主機的「AI Hub 每日備份」排程有在執行（維運手冊「備份」）。")

    cloud = s.get("cloud") or "off"
    if cloud == "off":
        out.append("雲端備份還沒設定：備份只存在這台主機上，主機壞了就沒有備份。設定方法見維運手冊「備份」。")
        return out
    if cloud == "error":
        out.append(f"雲端備份失敗：{s.get('cloud_message') or '原因不明'}")
    elif cloud == "pending":
        out.append("最近一份雲端備份還沒上傳到 OneDrive。請確認主機上的 OneDrive 已登入公司帳號、沒有暫停同步。")
    elif s.get("cloud_message"):
        out.append(f"雲端備份：{s['cloud_message']}")
    cloud_age = _age_days(s.get("cloud_ok_at"), now)
    if cloud in ("uploaded", "copied") and (cloud_age is None or cloud_age > MAX_AGE_DAYS):
        out.append(f"已經 {int(cloud_age or 0)} 天沒有新的雲端備份。")
    elif cloud in ("error", "pending") and cloud_age is not None and cloud_age > MAX_AGE_DAYS:
        out.append(f"上一份成功上傳的雲端備份是 {int(cloud_age)} 天前。")
    return out
