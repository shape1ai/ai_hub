<#
.SYNOPSIS
  安裝或更新 AI Hub 的過濾器（Function），並設為全域啟用。也可以用 -Remove 移除。
    -Function sandbox_images（預設）：開啟「程式碼解譯器」時，把對話裡的圖片放進沙盒 /mnt/uploads

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\install-function.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\install-function.ps1 -Remove

.NOTES
  原始碼：openwebui\functions\<名稱>.py。改了原始碼後再執行一次本腳本即可更新，不用重啟。
  做的事和管理者在「管理員設定 → 函式」貼上程式碼、打開「啟用」和「全域」一樣。
#>
param(
    [ValidateSet('sandbox_images')]
    [string]$Function = 'sandbox_images',
    [switch]$Remove
)
. "$PSScriptRoot\_common.ps1"

$FunctionId = "aihub_$Function"
$Source = Join-Path $Root "openwebui\functions\$Function.py"
if (-not (Test-Path $Source)) { throw "找不到原始碼：$Source" }

$py = @'
import asyncio, json, os, logging
logging.disable(logging.CRITICAL)
from sqlalchemy import text
from open_webui.internal.db import SessionLocal
from open_webui.models.functions import Functions, FunctionForm, FunctionMeta
from open_webui.utils.plugin import load_function_module_by_id, replace_imports

FID = os.environ["AIHUB_FUNCTION_ID"]
ACTION = os.environ.get("AIHUB_ACTION", "install")

s = SessionLocal()
admin = s.execute(text('SELECT id FROM "user" WHERE role = \'admin\' ORDER BY created_at LIMIT 1')).scalar()
s.close()


async def main():
    if ACTION == "remove":
        removed = False
        if await Functions.get_function_by_id(FID):
            removed = bool(await Functions.delete_function_by_id(FID))
        print(json.dumps({"ok": True, "removed": removed}))
        return

    content = replace_imports(open("/tmp/aihub_function.py", encoding="utf-8").read())
    instance, ftype, frontmatter, module = await load_function_module_by_id(FID, content=content)
    meta = FunctionMeta(description=frontmatter.get("description"), manifest=frontmatter)
    name = frontmatter.get("title") or FID
    if await Functions.get_function_by_id(FID):
        await Functions.update_function_by_id(FID, {"name": name, "content": content, "meta": meta.model_dump(),
                                                    "type": ftype}, user_id=admin, module=module)
        action = "updated"
    else:
        await Functions.insert_new_function(admin, ftype, FunctionForm(id=FID, name=name, content=content, meta=meta),
                                            module=module)
        action = "created"
    await Functions.update_function_by_id(FID, {"is_active": True, "is_global": True}, user_id=admin)
    f = await Functions.get_function_by_id(FID)
    print(json.dumps({"ok": bool(f and f.is_active and f.is_global), "action": action, "type": ftype}))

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
    Write-Step $(if ($Remove) { '移除過濾器' } else { '安裝／更新過濾器，並設為全域啟用' })
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = $py | docker compose exec -T -w /app/backend -e "AIHUB_FUNCTION_ID=$FunctionId" -e "AIHUB_ACTION=$action" open-webui python - 2>&1
    } finally { $ErrorActionPreference = $prev }
    $json = @($out) | Where-Object { "$_".TrimStart().StartsWith('{') } | Select-Object -Last 1
    if (-not $json) {
        Write-Fail '沒有收到結果。下面是 Open WebUI 的輸出：'
        @($out) | Select-Object -Last 15 | ForEach-Object { Write-Host "    $_" }
        exit 1
    }
    $r = $json | ConvertFrom-Json
    if (-not $r.ok) { Write-Fail "失敗：$json"; exit 1 }
    if ($Remove) { Write-Ok "已移除（$($r.removed)）" }
    else { Write-Ok "過濾器已$(if ($r.action -eq 'created') { '安裝' } else { '更新' })，全域啟用中。同仁重新整理頁面後生效。" }
} finally {
    if (-not $Remove) {
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { docker compose exec -T open-webui rm -f /tmp/aihub_function.py *> $null } finally { $ErrorActionPreference = $prev }
    }
    Pop-Location
}
