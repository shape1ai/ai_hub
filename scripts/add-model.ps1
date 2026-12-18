<#
.SYNOPSIS
  一行指令新增或移除聊天模型（不用手改設定檔）。
  會自動：備份設定 → 寫入 litellm\config.yaml → 重啟 LiteLLM（失敗自動還原）→
  發一句極短的測試（不到 1 美分）並確認花費不是 $0 → 在 Open WebUI 開啟並公開給所有同仁。

.PARAMETER Name
  模型代號，和 OpenAI 價目表上的一模一樣，例如 gpt-7-luna。

.PARAMETER InputPrice / OutputPrice / CachedPrice
  官方價目表上「每 100 萬 tokens」的美元價格（Input、Output、Cached input），直接照抄數字。
  CachedPrice 可省略，省略時以 Input 的十分之一估算。

.PARAMETER Description
  同仁在模型選單看到的中文說明（可省略，會自動寫上價格）。

.PARAMETER Provider
  openai（預設）或 gemini。

.PARAMETER Remove
  移除這個模型（LiteLLM 與 Open WebUI 都會移除；歷史花費仍保留在儀表板）。

.EXAMPLE
  .\scripts\add-model.ps1 -Name gpt-7-luna -InputPrice 0.10 -OutputPrice 0.50
.EXAMPLE
  .\scripts\add-model.ps1 -Name gpt-7-luna -InputPrice 0.10 -OutputPrice 0.50 -CachedPrice 0.01 -Description "最便宜、最快：日常文書"
.EXAMPLE
  .\scripts\add-model.ps1 -Name gpt-6-luna -Remove

.PARAMETER DisplayName
  同仁在模型選單看到的名稱（例如 "GPT-7 Luna 輕度"，官方名稱 + 推理等級）。省略時用模型代號。

.PARAMETER Effort
  推理程度預設值：low（預設，快、省）、medium、high，或 none。
  「思考」「深度思考」等選項請依維運手冊在管理者面板另外新增。
#>
param(
    [Parameter(Mandatory = $true)][string]$Name,
    [double]$InputPrice = -1,
    [double]$OutputPrice = -1,
    [double]$CachedPrice = -1,
    [string]$Description = '',
    [string]$DisplayName = '',
    [ValidateSet('low', 'medium', 'high', 'none', 'default')][string]$Effort = 'low',
    [ValidateSet('openai', 'gemini')][string]$Provider = 'openai',
    [switch]$Remove,
    [switch]$SkipTest
)
. "$PSScriptRoot\_common.ps1"

$ConfigPath = Join-Path $Root 'litellm\config.yaml'
$Marker = '  # [add-model.ps1]'
$TestUser = 'model-test@ai-hub.local'
$Protected = @('gpt-image', 'nano-banana', 'veo')
$Inv = [System.Globalization.CultureInfo]::InvariantCulture

function Format-PerToken([double]$PerMillion) {
    # 每 100 萬 tokens 的價格 → 每 token 的價格（不用科學記號，YAML 才讀得懂）
    return ([decimal]$PerMillion / [decimal]1000000).ToString($Inv)
}

function Read-ConfigLines { return [System.IO.File]::ReadAllText($ConfigPath) -split "`r?`n" }

function Write-ConfigLines([string[]]$Lines) {
    [System.IO.File]::WriteAllText($ConfigPath, ($Lines -join "`n"), $Utf8NoBom)
}

function Find-ModelLine([string[]]$Lines, [string]$ModelName) {
    for ($i = 0; $i -lt $Lines.Count; $i++) {
        if ($Lines[$i] -match "^  - model_name:\s*$([regex]::Escape($ModelName))\s*$") { return $i }
    }
    return -1
}

function Restart-LiteLLM {
    # PowerShell 5.1 在 Stop 模式下轉向原生程式的輸出會直接中斷，這裡暫時放寬
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { docker compose restart litellm *> $null } finally { $ErrorActionPreference = $prev }
    $deadline = (Get-Date).AddSeconds(240)
    do {
        Start-Sleep -Seconds 5
        try {
            if ((Invoke-WebRequest 'http://127.0.0.1:4000/health/liveliness' -UseBasicParsing -TimeoutSec 5).StatusCode -eq 200) { return $true }
        } catch { }
    } while ((Get-Date) -lt $deadline)
    return $false
}

function Restore-Config([string]$BackupFile, [string]$Why) {
    Write-Fail $Why
    Write-Host '    正在把設定檔還原成修改前的版本並重啟……' -ForegroundColor Yellow
    Copy-Item $BackupFile $ConfigPath -Force
    if (Restart-LiteLLM) { Write-Ok '已還原，服務恢復正常（什麼都沒有改變）' }
    else { Write-Fail '還原後 LiteLLM 仍沒有恢復，請執行 docker compose logs --tail 50 litellm 查看，或找 AI 助手協助。' }
    exit 1
}

function Invoke-OpenWebUIModel([string]$Action, [string]$ModelName, [string]$Desc) {
    # 在 Open WebUI 容器裡用它自己的程式新增／移除模型設定（和管理者面板做的事一樣）
    $py = @'
import asyncio, json, os, logging
logging.disable(logging.CRITICAL)
from sqlalchemy import text
from open_webui.internal.db import SessionLocal
from open_webui.models.models import Models, ModelForm
from open_webui.models.access_grants import AccessGrants
from open_webui.models.tools import Tools

name, action, desc = os.environ["AIHUB_MODEL"], os.environ["AIHUB_ACTION"], os.environ.get("AIHUB_DESC") or None
display = os.environ.get("AIHUB_DISPLAY") or name
effort = os.environ.get("AIHUB_EFFORT") or ""
s = SessionLocal()
admin = s.execute(text('SELECT id FROM "user" WHERE role = \'admin\' ORDER BY created_at LIMIT 1')).scalar()
names = [name]
if action == "remove":
    # 以這個模型為底的「思考」「深度思考」等選項也一起移除，避免留下指向已刪除模型的選項
    names += [r[0] for r in s.execute(text("SELECT id FROM model WHERE base_model_id = :n"), {"n": name})]
refs = sorted({r[0] for n in names for r in s.execute(text(
    "SELECT key FROM config WHERE key IN ('ui.default_models','task.model.default','task.model.external') "
    "AND value::text = :v"), {"v": json.dumps(n)})})
s.close()

async def main():
    grants = [{"principal_type": "user", "principal_id": "*", "permission": "read"}]
    if action == "add":
        params = {"reasoning_effort": effort} if effort and effort != "default" else {}
        meta = {"description": desc}
        # Attach the AI Hub tools (scripts/install-tool.ps1) that are installed; keep tools already on the model
        existing = await Models.get_model_by_id(name)
        tool_ids = list(((existing.meta.model_dump() if existing else {}) or {}).get("toolIds") or [])
        for tool_id in ("aihub_file_output", "aihub_project_knowledge", "aihub_image_tools", "aihub_video_tools"):
            if await Tools.get_tool_by_id(tool_id) and tool_id not in tool_ids:
                tool_ids.append(tool_id)
        if tool_ids:
            meta["toolIds"] = tool_ids
        # 「圖片」開關預設開啟（2026-12-18 管理者決定；何時生圖由專案選單過濾器的規則約束）
        meta["defaultFeatureIds"] = ["image_generation"]
        form = ModelForm(id=name, base_model_id=None, name=display, meta=meta, params=params,
                         access_grants=grants, is_active=True)
        if existing:
            await Models.update_model_by_id(name, form, user_id=admin)
        else:
            await Models.insert_new_model(form, admin)
        await AccessGrants.set_access_grants("model", name, grants)
        m = await Models.get_model_by_id(name)
        print(json.dumps({"ok": bool(m and m.is_active), "refs": refs}))
    else:
        ok = True
        for n in names:
            if await Models.get_model_by_id(n):
                await AccessGrants.revoke_all_access("model", n)
                ok = bool(await Models.delete_model_by_id(n)) and ok
        print(json.dumps({"ok": ok, "refs": refs, "removed": names}))

asyncio.run(main())
'@
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = $py | docker compose exec -T -w /app/backend -e "AIHUB_MODEL=$ModelName" -e "AIHUB_ACTION=$Action" -e "AIHUB_DESC=$Desc" `
            -e "AIHUB_DISPLAY=$DisplayName" -e "AIHUB_EFFORT=$Effort" open-webui python - 2>$null
    } finally { $ErrorActionPreference = $prev }
    $json = @($out) | Where-Object { "$_".TrimStart().StartsWith('{') } | Select-Object -Last 1
    if (-not $json) { return $null }
    return ($json | ConvertFrom-Json)
}

# ------------------------------------------------------------------ 檢查輸入
if ($Name -notmatch '^[a-z0-9][a-z0-9.\-]*$') { throw "模型代號「$Name」格式不對：只能有小寫英文、數字、句點、減號，例如 gpt-7-luna。" }
if ($Protected -contains $Name) { throw "$Name 是圖片／影片模型的固定名稱，請依維運手冊手動調整，不要用這個腳本。" }
if (-not $Remove) {
    if ($InputPrice -le 0 -or $OutputPrice -le 0) { throw '請填 -InputPrice 與 -OutputPrice（官方價目表上每 100 萬 tokens 的美元價格，例如 -InputPrice 0.10 -OutputPrice 0.50）。' }
    if ($InputPrice -gt 500 -or $OutputPrice -gt 2000) { throw '價格看起來太高了，請確認填的是「每 100 萬 tokens」的價格。' }
    if ($CachedPrice -lt 0) {
        $CachedPrice = [math]::Round($InputPrice / 10, 6)
        Write-Warn2 "沒有填 -CachedPrice，以 Input 的十分之一估算：$CachedPrice"
    }
    if (-not $Description) {
        $Description = "$Name（輸入 `$$($InputPrice.ToString($Inv))／輸出 `$$($OutputPrice.ToString($Inv)) 每百萬 tokens）"
    }
}

Push-Location $Root
try {
    Assert-Docker
    $envMap = Read-EnvFile
    $keyVar = if ($Provider -eq 'gemini') { 'GEMINI_API_KEY' } else { 'OPENAI_API_KEY' }
    if (-not $Remove -and [string]::IsNullOrWhiteSpace($envMap[$keyVar])) { throw ".env 裡的 $keyVar 是空的，這一家的模型無法使用。" }

    $lines = Read-ConfigLines
    $at = Find-ModelLine $lines $Name

    # 先備份設定檔
    $histDir = Join-Path $Root 'backups\config-history'
    New-Item -ItemType Directory -Force -Path $histDir | Out-Null
    $backupFile = Join-Path $histDir ("config.yaml.{0}.bak" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
    Copy-Item $ConfigPath $backupFile

    if ($Remove) {
        # ------------------------------------------------------------- 移除
        Write-Step "移除模型 $Name"
        if ($at -lt 0) {
            Write-Warn2 "litellm\config.yaml 裡沒有啟用中的 $Name（可能已移除）。只清 Open WebUI 的設定。"
        } else {
            $end = $at + 1
            while ($end -lt $lines.Count -and $lines[$end] -match '^    ') { $end++ }
            $start = $at
            if ($start -gt 0 -and $lines[$start - 1] -match '^  # \[add-model\] ') {
                $start--
                # 新增時區塊後面多加了一個空行，移除時一起拿掉，避免空行越積越多
                if ($end -lt $lines.Count -and $lines[$end] -eq '') { $end++ }
            }
            $keep = @()
            if ($start -gt 0) { $keep += $lines[0..($start - 1)] }
            if ($end -lt $lines.Count) { $keep += $lines[$end..($lines.Count - 1)] }
            Write-ConfigLines $keep
            Write-Ok '已從 litellm\config.yaml 移除'
            Write-Step '重啟 LiteLLM'
            if (-not (Restart-LiteLLM)) { Restore-Config $backupFile 'LiteLLM 重啟後沒有恢復正常。' }
            Write-Ok 'LiteLLM 正常'
        }
        Write-Step '從 Open WebUI 移除'
        $r = Invoke-OpenWebUIModel 'remove' $Name ''
        if ($r -and $r.ok) { Write-Ok ('已移除，同仁的模型選單不再出現：' + (@($r.removed) -join '、')) } else { Write-Warn2 '自動移除失敗，請到 Open WebUI 管理者面板 → 設定 → 模型 手動刪除。' }
        if ($r -and $r.refs -and @($r.refs).Count -gt 0) {
            Write-Fail ("注意：它還是「" + ((@($r.refs) | ForEach-Object { @{ 'ui.default_models' = '新對話預設模型'; 'task.model.default' = '背景任務模型'; 'task.model.external' = '背景任務模型' }[$_] } | Select-Object -Unique) -join '、') + "」。請到管理者面板改成其他模型（預設模型：設定 → 模型 右上角；任務模型：設定 → 介面）。")
        }
        Write-Host ''
        Write-Host "完成：$Name 已移除。歷史花費仍保留在儀表板。" -ForegroundColor Green
        return
    }

    # ----------------------------------------------------------------- 新增
    Write-Step "新增模型 $Name（$Provider）"
    if ($at -ge 0) { throw "$Name 已經在模型清單裡。要改價格請先執行：.\scripts\add-model.ps1 -Name $Name -Remove，再重新新增。" }
    $markerAt = -1
    for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i].StartsWith($Marker)) { $markerAt = $i; break } }
    if ($markerAt -lt 0) { throw "在 litellm\config.yaml 找不到這一行：$Marker …（請勿刪除）。可從 git 還原：git checkout litellm/config.yaml" }

    # OpenAI 模型和 Luna／Sol／Astra 一樣開網路搜尋（說明見 config.yaml 開頭的「網路搜尋」）
    if ($Provider -eq 'openai') {
        $routeLines = @("      model: openai/responses/$Name", "      api_key: os.environ/$keyVar", '      tools:', '        - type: web_search')
        $modeLines = @('      mode: responses', '      search_context_cost_per_query: {search_context_size_low: 0.01, search_context_size_medium: 0.01, search_context_size_high: 0.01}')
    } else {
        $routeLines = @("      model: $Provider/$Name", "      api_key: os.environ/$keyVar")
        $modeLines = @('      mode: chat')
    }
    $block = @(
        "  # [add-model] $(Get-Date -Format 'yyyy-MM-dd') 新增，官方價格（每 100 萬 tokens）：輸入 `$$($InputPrice.ToString($Inv)) / 快取 `$$($CachedPrice.ToString($Inv)) / 輸出 `$$($OutputPrice.ToString($Inv))",
        "  - model_name: $Name",
        "    litellm_params:") + $routeLines + @(
        "    model_info:") + $modeLines + @(
        "      input_cost_per_token: $(Format-PerToken $InputPrice)",
        "      cache_read_input_token_cost: $(Format-PerToken $CachedPrice)",
        "      output_cost_per_token: $(Format-PerToken $OutputPrice)",
        "      supports_vision: true",
        ""
    )
    $newLines = @()
    if ($markerAt -gt 0) { $newLines += $lines[0..($markerAt - 1)] }
    $newLines += $block
    $newLines += $lines[$markerAt..($lines.Count - 1)]
    Write-ConfigLines $newLines
    Write-Ok '已寫入 litellm\config.yaml（修改前的版本已備份）'

    Write-Step '重啟 LiteLLM（約 1 分鐘）'
    if (-not (Restart-LiteLLM)) { Restore-Config $backupFile 'LiteLLM 重啟後沒有恢復正常。' }
    try {
        $info = (Invoke-LiteLLM 'Get' '/model/info').data | Where-Object { $_.model_name -eq $Name } | Select-Object -First 1
    } catch { $info = $null }
    if (-not $info) { Restore-Config $backupFile "LiteLLM 沒有載入 $Name。" }
    Write-Ok "LiteLLM 已載入 $Name"

    if (-not $SkipTest) {
        Write-Step '發一句極短的測試（花費不到 1 美分）'
        $body = @{ model = $Name; messages = @(@{ role = 'user'; content = 'Reply with exactly: OK' }); tags = @('project:內部／未分類') } | ConvertTo-Json -Depth 5 -Compress
        $headers = @{ Authorization = "Bearer $($envMap['OPENWEBUI_LITELLM_KEY'])"; 'x-openwebui-user-email' = $TestUser }
        try {
            $resp = Invoke-RestMethod 'http://127.0.0.1:4000/v1/chat/completions' -Method Post -Headers $headers `
                -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 120
            Write-Ok "模型有回應：$($resp.choices[0].message.content)"
        } catch {
            $detail = if ($_.ErrorDetails.Message) { $_.ErrorDetails.Message } else { $_.Exception.Message }
            Restore-Config $backupFile ("測試失敗，通常是模型代號打錯或帳號還不能用這個模型：" + $detail.Substring(0, [Math]::Min(300, $detail.Length)))
        }
        Start-Sleep -Seconds 12
        $sql = "SELECT spend FROM `"LiteLLM_SpendLogs`" WHERE model_group = '$Name' AND end_user = '$TestUser' ORDER BY `"startTime`" DESC LIMIT 1;"
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $spend = ($sql | docker compose exec -T postgres psql -U postgres -d litellm -t -A 2>$null | Select-Object -First 1) }
        finally { $ErrorActionPreference = $prev }
        if ($spend -and [double]::Parse("$spend".Trim(), $Inv) -gt 0) {
            Write-Ok ("花費有正確記錄：這次測試 `${0:0.000000}" -f [double]::Parse("$spend".Trim(), $Inv))
        } else {
            Write-Warn2 '花費紀錄是 $0 或還沒寫入。1 分鐘後到儀表板「依類別與模型」確認；若一直是 $0，請檢查價格。'
        }
    }

    Write-Step '在 Open WebUI 開啟並公開給所有同仁'
    $r = Invoke-OpenWebUIModel 'add' $Name $Description
    if ($r -and $r.ok) { Write-Ok "完成，同仁重新整理頁面就會在模型選單看到它（推理程度預設：$Effort）" }
    else { Write-Warn2 '自動設定失敗，請到 Open WebUI 管理者面板 → 設定 → 模型：把它打開並設為公開。' }

    Write-Host ''
    Write-Host "完成：$Name 已可使用。" -ForegroundColor Green
    Write-Host '還剩（選擇性）：'
    Write-Host '  - 要不要改成新對話的預設模型：管理者面板 → 設定 → 模型 右上角'
    Write-Host '  - 要淘汰的舊模型：.\scripts\add-model.ps1 -Name <舊模型> -Remove'
    Write-Host '  - 更新 同仁使用說明.md 的模型表格'
} finally {
    Pop-Location
}
