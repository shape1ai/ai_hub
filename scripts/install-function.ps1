<#
.SYNOPSIS
  安裝或更新 AI Hub 的過濾器（Function）。也可以用 -Remove 移除。
    -Function sandbox_images（預設）：開啟「程式碼解譯器」時，把對話裡的圖片放進沙盒 /mnt/uploads（全域啟用）
    -Function google_search：Gemini 的「Google 搜尋」開關（不是全域，只掛在 gemini- 開頭的啟用中模型；
                             同仁在輸入框「＋」裡自己打開，預設關閉）

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\install-function.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\install-function.ps1 -Function google_search
  powershell -ExecutionPolicy Bypass -File .\scripts\install-function.ps1 -Function google_search -Remove

.NOTES
  原始碼：openwebui\functions\<名稱>.py。改了原始碼後再執行一次本腳本即可更新，不用重啟。
  做的事和管理者在「管理員設定 → 函式」貼上程式碼、打開「啟用」（和「全域」，或在模型設定勾選過濾器）一樣。
  新增 Gemini 模型後，再執行一次 -Function google_search 就會掛上去。
#>
param(
    [ValidateSet('sandbox_images', 'google_search')]
    [string]$Function = 'sandbox_images',
    [switch]$Remove
)
. "$PSScriptRoot\_common.ps1"

# 全域過濾器：所有模型都跑。非全域：只掛在 model id 符合 $ModelPattern 的啟用中模型（meta.filterIds）。
$Settings = @{
    sandbox_images = @{ Global = $true;  ModelPattern = '' }
    google_search  = @{ Global = $false; ModelPattern = '^gemini-' }
}
$IsGlobal = $Settings[$Function].Global
$ModelPattern = $Settings[$Function].ModelPattern

$FunctionId = "aihub_$Function"
$Source = Join-Path $Root "openwebui\functions\$Function.py"
if (-not (Test-Path $Source)) { throw "找不到原始碼：$Source" }

$py = @'
import asyncio, json, os, re, logging
logging.disable(logging.CRITICAL)
from sqlalchemy import text
from open_webui.internal.db import SessionLocal
from open_webui.models.functions import Functions, FunctionForm, FunctionMeta
from open_webui.models.models import Models, ModelForm
from open_webui.models.access_grants import AccessGrants
from open_webui.utils.plugin import load_function_module_by_id, replace_imports

FID = os.environ["AIHUB_FUNCTION_ID"]
ACTION = os.environ.get("AIHUB_ACTION", "install")
IS_GLOBAL = os.environ.get("AIHUB_GLOBAL") == "1"
PATTERN = os.environ.get("AIHUB_MODEL_PATTERN") or ""

s = SessionLocal()
admin = s.execute(text('SELECT id FROM "user" WHERE role = \'admin\' ORDER BY created_at LIMIT 1')).scalar()
s.close()


def grant_dicts(model):
    out = []
    for g in (model.access_grants or []):
        g = g if isinstance(g, dict) else g.model_dump()
        out.append({k: g.get(k) for k in ("principal_type", "principal_id", "permission")})
    return out


async def set_model_filter(model, attach):
    meta = dict(model.meta.model_dump() if hasattr(model.meta, "model_dump") else (model.meta or {}))
    ids = [f for f in (meta.get("filterIds") or []) if f != FID]
    if attach:
        ids.append(FID)
    if ids == (meta.get("filterIds") or []):
        return False
    meta["filterIds"] = ids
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
            if await set_model_filter(m, False):
                changed.append(m.id)
        removed = False
        if await Functions.get_function_by_id(FID):
            removed = bool(await Functions.delete_function_by_id(FID))
        print(json.dumps({"ok": True, "removed": removed, "models": changed}))
        return

    content = replace_imports(open("/tmp/aihub_function.py", encoding="utf-8").read())
    instance, ftype, frontmatter, module = await load_function_module_by_id(FID, content=content)
    meta = FunctionMeta(description=frontmatter.get("description"), manifest=frontmatter).model_dump()
    meta["toggle"] = ftype == "filter" and bool(getattr(instance, "toggle", False))
    name = frontmatter.get("title") or FID
    if await Functions.get_function_by_id(FID):
        await Functions.update_function_by_id(FID, {"name": name, "content": content, "meta": meta,
                                                    "type": ftype}, user_id=admin, module=module)
        action = "updated"
    else:
        await Functions.insert_new_function(admin, ftype, FunctionForm(id=FID, name=name, content=content,
                                                                       meta=FunctionMeta(**meta)), module=module)
        action = "created"
    await Functions.update_function_by_id(FID, {"is_active": True, "is_global": IS_GLOBAL}, user_id=admin)
    if not IS_GLOBAL and PATTERN:
        for m in await Models.get_all_models():
            if m.is_active and re.search(PATTERN, m.id) and await set_model_filter(m, True):
                changed.append(m.id)
    attached = [m.id for m in await Models.get_all_models()
                if FID in ((m.meta.model_dump() if hasattr(m.meta, "model_dump") else (m.meta or {})).get("filterIds") or [])]
    f = await Functions.get_function_by_id(FID)
    ok = bool(f and f.is_active and bool(f.is_global) == IS_GLOBAL and (IS_GLOBAL or attached))
    print(json.dumps({"ok": ok, "action": action, "type": ftype, "toggle": meta["toggle"],
                      "global": IS_GLOBAL, "models": changed, "attached": attached}))

asyncio.run(main())
'@

Push-Location $Root
try {
    Assert-Docker
    $action = 'install'
    if ($Remove) { $action = 'remove' }
    if (-not $Remove) {
        Write-Step '複製原始碼到 Open WebUI'
        Invoke-Native 'docker compose cp' { docker compose cp $Source 'open-webui:/tmp/aihub_function.py' }
    }
    Write-Step $(if ($Remove) { '移除過濾器' } else { '安裝／更新過濾器' })
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = $py | docker compose exec -T -w /app/backend -e "AIHUB_FUNCTION_ID=$FunctionId" -e "AIHUB_ACTION=$action" -e "AIHUB_GLOBAL=$(if ($IsGlobal) { '1' } else { '0' })" -e "AIHUB_MODEL_PATTERN=$ModelPattern" open-webui python - 2>&1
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
        Write-Ok "已移除（$($r.removed)）"
        if (@($r.models).Count -gt 0) { Write-Ok "已從這些模型拿掉：$((@($r.models)) -join '、')" }
    } else {
        $verb = $(if ($r.action -eq 'created') { '安裝' } else { '更新' })
        if ($r.global) { Write-Ok "過濾器已$verb，全域啟用中。" }
        else { Write-Ok "過濾器已$verb，掛在：$((@($r.attached)) -join '、')" }
        Write-Host '    同仁重新整理頁面後生效。' -ForegroundColor Gray
    }
} finally {
    if (-not $Remove) {
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { docker compose exec -T open-webui rm -f /tmp/aihub_function.py *> $null } finally { $ErrorActionPreference = $prev }
    }
    Pop-Location
}
