<#
.SYNOPSIS
  安裝或更新 AI Hub 的工具，並掛到所有啟用中的聊天模型。也可以用 -Remove 移除（同時從模型上拿掉）。
    -Tool file_output（預設）：產生檔案（TXT／Markdown／Word／Excel／SVG）
    -Tool project_knowledge：加入專案知識庫
    -Tool image_tools：圖片處理（轉向量 SVG、燙金模擬）
    -Tool video_tools：影片生成（Gemini Omni）

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\install-tool.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\install-tool.ps1 -Tool project_knowledge
  powershell -ExecutionPolicy Bypass -File .\scripts\install-tool.ps1 -Remove

.NOTES
  工具原始碼：openwebui\tools\<工具名>.py。改了原始碼後再執行一次本腳本即可更新，不用重啟。
  做的事和管理者在「工作區 → 工具」貼上程式碼一樣，另外：
    - 開放給所有同仁使用（只能用，不能看或改程式碼）
    - 掛到每個啟用中的聊天模型，同仁不用自己打開
#>
param(
    [ValidateSet('file_output', 'project_knowledge', 'image_tools', 'video_tools')]
    [string]$Tool = 'file_output',
    [switch]$Remove
)
. "$PSScriptRoot\_common.ps1"

$ToolId = "aihub_$Tool"
$Source = Join-Path $Root "openwebui\tools\$Tool.py"
if (-not (Test-Path $Source)) { throw "找不到工具原始碼：$Source" }

$py = @'
import asyncio, json, os, logging
logging.disable(logging.CRITICAL)
from sqlalchemy import text
from open_webui.internal.db import SessionLocal
from open_webui.models.tools import Tools, ToolForm, ToolMeta
from open_webui.models.models import Models, ModelForm
from open_webui.models.access_grants import AccessGrants
from open_webui.utils.plugin import load_tool_module_by_id, replace_imports
from open_webui.utils.tools import get_tool_specs

TOOL_ID = os.environ["AIHUB_TOOL_ID"]
ACTION = os.environ.get("AIHUB_ACTION", "install")
GRANTS = [{"principal_type": "user", "principal_id": "*", "permission": "read"}]

s = SessionLocal()
admin = s.execute(text('SELECT id FROM "user" WHERE role = \'admin\' ORDER BY created_at LIMIT 1')).scalar()
s.close()


def grant_dicts(model):
    out = []
    for g in (model.access_grants or []):
        g = g if isinstance(g, dict) else g.model_dump()
        out.append({k: g.get(k) for k in ("principal_type", "principal_id", "permission")})
    return out


async def set_model_tool(model, attach):
    meta = dict(model.meta.model_dump() if hasattr(model.meta, "model_dump") else (model.meta or {}))
    ids = [t for t in (meta.get("toolIds") or []) if t != TOOL_ID]
    if attach:
        ids.append(TOOL_ID)
    if ids == (meta.get("toolIds") or []):
        return False
    meta["toolIds"] = ids
    grants = grant_dicts(model)
    params = model.params.model_dump() if hasattr(model.params, "model_dump") else (model.params or {})
    form = ModelForm(id=model.id, base_model_id=model.base_model_id, name=model.name, meta=meta,
                     params=params, is_active=model.is_active)
    await Models.update_model_by_id(model.id, form, user_id=admin)
    await AccessGrants.set_access_grants("model", model.id, grants)  # keep who can use the model unchanged
    return True


async def main():
    changed = []
    if ACTION == "remove":
        for m in await Models.get_all_models():
            if await set_model_tool(m, False):
                changed.append(m.id)
        removed = False
        if await Tools.get_tool_by_id(TOOL_ID):
            removed = bool(await Tools.delete_tool_by_id(TOOL_ID))
        print(json.dumps({"ok": True, "removed": removed, "models": changed}))
        return

    content = replace_imports(open("/tmp/aihub_tool.py", encoding="utf-8").read())
    module, frontmatter, _ = await load_tool_module_by_id(TOOL_ID, content=content)
    meta = ToolMeta(description=frontmatter.get("description"), manifest=frontmatter,
                    has_user_valves=hasattr(module, "UserValves"))
    specs = get_tool_specs(module)
    name = frontmatter.get("title") or TOOL_ID
    if await Tools.get_tool_by_id(TOOL_ID):
        await Tools.update_tool_by_id(TOOL_ID, {"name": name, "content": content, "meta": meta.model_dump(),
                                                "specs": specs}, user_id=admin, module=module)
        action = "updated"
    else:
        await Tools.insert_new_tool(admin, ToolForm(id=TOOL_ID, name=name, content=content, meta=meta,
                                                    access_grants=GRANTS), specs, module=module)
        action = "created"
    await AccessGrants.set_access_grants("tool", TOOL_ID, GRANTS)
    for m in await Models.get_all_models():
        if m.is_active and await set_model_tool(m, True):
            changed.append(m.id)
    tool = await Tools.get_tool_by_id(TOOL_ID)
    print(json.dumps({"ok": bool(tool and tool.is_active), "action": action,
                      "functions": [x.get("name") for x in specs], "models": changed}))

asyncio.run(main())
'@

Push-Location $Root
try {
    Assert-Docker
    $action = 'install'
    if ($Remove) { $action = 'remove' }
    if (-not $Remove) {
        Write-Step '複製工具原始碼到 Open WebUI'
        Invoke-Native 'docker compose cp' { docker compose cp $Source 'open-webui:/tmp/aihub_tool.py' }
    }
    Write-Step $(if ($Remove) { '移除工具' } else { '安裝／更新工具，並掛到聊天模型' })
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = $py | docker compose exec -T -w /app/backend -e "AIHUB_TOOL_ID=$ToolId" -e "AIHUB_ACTION=$action" open-webui python - 2>&1
    } finally { $ErrorActionPreference = $prev }
    $json = @($out) | Where-Object { "$_".TrimStart().StartsWith('{') } | Select-Object -Last 1
    if (-not $json) {
        Write-Fail '沒有收到結果。下面是 Open WebUI 的輸出：'
        @($out) | Select-Object -Last 15 | ForEach-Object { Write-Host "    $_" }
        exit 1
    }
    $r = $json | ConvertFrom-Json
    if (-not $r.ok) { Write-Fail "失敗：$json"; exit 1 }
    if ($Remove) {
        Write-Ok "已移除工具（$($r.removed)），並從這些模型拿掉：$((@($r.models)) -join '、')"
    } else {
        Write-Ok "工具已$(if ($r.action -eq 'created') { '安裝' } else { '更新' })，提供：$((@($r.functions)) -join '、')"
        if (@($r.models).Count -gt 0) { Write-Ok "新掛上的模型：$((@($r.models)) -join '、')" } else { Write-Ok '所有啟用中的模型都已經掛好了' }
        Write-Host '    同仁重新整理頁面後生效。' -ForegroundColor Gray
    }
} finally {
    if (-not $Remove) {
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { docker compose exec -T open-webui rm -f /tmp/aihub_tool.py *> $null } finally { $ErrorActionPreference = $prev }
    }
    Pop-Location
}
