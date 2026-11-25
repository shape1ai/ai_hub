"""
title: 專案選單（AI Hub 記帳）
author: ai-hub
version: 1.0.0
description: 同仁在聊天畫面右上角「控制項」→ Valves 選「目前專案」；每筆請求自動貼上專案標籤（project:專案名），LiteLLM 依此記帳。專案 = Open WebUI 群組。
"""

# =====================================================================
# 安裝方式（管理者）：
#   管理者面板 → 函式（Functions）→ ＋ → 貼上本檔全部內容 → 儲存
#   → 打開「啟用」→ 在「⋯」選單打開「全域（Global）」，讓所有模型都套用。
#
# 專案規則（與儀表板共用，改規則要兩邊一起改）：
#   * 每個 Open WebUI「群組」就是一個專案，群組名稱 = 專案名稱。
#   * 群組名稱以「[結案]」開頭 → 已結案，不出現在選單、不能再選。
#   * 群組名稱以「[非專案]」開頭 → 一般權限用群組，不出現在選單。
#   * 同仁只看得到、也只能選自己所屬群組的專案；送出時會再檢查一次。
#   * 沒選專案 → 記在「內部／未分類」。
#
# 人的身分不靠這個外掛：Open WebUI 後端會自動把登入者 email 放在
# X-OpenWebUI-User-Email 標頭送給 LiteLLM。所以就算這個外掛故障或被停用，
# 花費仍然會記到人，只是專案會變成未分類。
# =====================================================================

import logging
from typing import Optional

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

UNCLASSIFIED = "內部／未分類"
TAG_PREFIX = "project:"
CLOSED_PREFIX = "[結案]"
NON_PROJECT_PREFIX = "[非專案]"


def _is_project_group(name: str) -> bool:
    name = (name or "").strip()
    return bool(name) and not (
        name.startswith(CLOSED_PREFIX) or name.startswith(NON_PROJECT_PREFIX)
    )


def _group_name(group) -> str:
    if isinstance(group, dict):
        return str(group.get("name") or "")
    return str(getattr(group, "name", "") or "")


def _member_groups(user_id: str) -> list:
    """取得使用者所屬的群組。不同版本的 Open WebUI 函式名稱略有不同，逐一嘗試。"""
    from open_webui.models.groups import Groups  # 只在 Open WebUI 裡面才有

    if hasattr(Groups, "get_groups_by_member_id"):
        return list(Groups.get_groups_by_member_id(user_id) or [])

    # 備援：列出全部群組，自己檢查成員
    groups = []
    for g in Groups.get_groups() or []:
        member_ids = None
        if hasattr(Groups, "get_group_user_ids_by_id"):
            member_ids = Groups.get_group_user_ids_by_id(getattr(g, "id", None))
        if member_ids is None:
            member_ids = getattr(g, "user_ids", None) or []
        if user_id in (member_ids or []):
            groups.append(g)
    return groups


def project_names_for_user(user_id: Optional[str]) -> list:
    """回傳這位使用者可以選的專案名稱（已排序）。"""
    if not user_id:
        return []
    names = {_group_name(g).strip() for g in _member_groups(user_id)}
    return sorted(n for n in names if _is_project_group(n))


class Filter:
    class Valves(BaseModel):
        priority: int = Field(
            default=0, description="執行順序（數字越小越先執行），一般不用改"
        )

    class UserValves(BaseModel):
        current_project: str = Field(
            default=UNCLASSIFIED,
            title="目前專案",
            description="之後送出的每一筆都記在這個專案，直到你改選其他專案",
            json_schema_extra={
                "input": {"type": "select", "options": "get_project_options"}
            },
        )

        @classmethod
        def get_project_options(cls, __user__=None) -> list:
            options = [UNCLASSIFIED]
            try:
                user_id = (__user__ or {}).get("id")
                options += project_names_for_user(user_id)
            except Exception:
                log.exception("[專案選單] 讀取群組失敗")
            return options

    def __init__(self):
        self.valves = self.Valves()

    def inlet(self, body: dict, __user__: Optional[dict] = None) -> dict:
        user = __user__ or {}
        user_valves = user.get("valves")
        selected = getattr(user_valves, "current_project", None) or UNCLASSIFIED
        selected = str(selected).strip() or UNCLASSIFIED

        if selected != UNCLASSIFIED:
            try:
                allowed = project_names_for_user(user.get("id"))
            except Exception:
                # 查不到群組時不擋同仁工作，但記為未分類並留下紀錄
                log.exception("[專案選單] 檢查專案權限失敗，本筆記為未分類")
                allowed = None
                selected = UNCLASSIFIED

            if allowed is not None and selected not in allowed:
                raise Exception(
                    f"你不在專案「{selected}」，或這個專案已結案。"
                    "請到右上角「控制項」→ Valves →「專案選單」重新選擇目前專案。"
                )

        # 一律覆寫，不接受使用者自己送來的標籤（避免記到別人的專案）
        body["tags"] = [TAG_PREFIX + selected]
        return body
