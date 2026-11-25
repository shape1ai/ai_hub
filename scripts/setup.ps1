<#
.SYNOPSIS
  第一次架設（也可以重複執行）：產生內部密碼 → 啟動資料庫與 LiteLLM → 建立 Open WebUI 專用金鑰
  → 啟動 Open WebUI 與儀表板 → 授權儀表板唯讀帳號。
  不會刪除任何資料；已經存在的設定與金鑰會保留。
.EXAMPLE
  .\scripts\setup.ps1
#>
. "$PSScriptRoot\_common.ps1"

Push-Location $Root
try {
    Write-Step '檢查 Docker'
    Assert-Docker
    Write-Ok 'Docker 正在執行'

    & "$PSScriptRoot\init-env.ps1"
    $envMap = Read-EnvFile

    Write-Step '啟動 PostgreSQL 與 LiteLLM'
    Invoke-Native 'docker compose up（postgres、litellm）' { docker compose up -d postgres litellm }
    Wait-Http 'http://127.0.0.1:4000/health/liveliness' 'litellm' 420

    Write-Step 'Open WebUI 專用的 LiteLLM 金鑰'
    if ([string]::IsNullOrWhiteSpace($envMap['OPENWEBUI_LITELLM_KEY'])) {
        try {
            $resp = Invoke-LiteLLM 'Post' '/key/generate' @{
                key_alias = 'open-webui'
                metadata  = @{ purpose = 'Open WebUI 連到 LiteLLM 的唯一連線（不是主金鑰）' }
            }
        } catch {
            throw "建立金鑰失敗：$($_.Exception.Message)。若訊息提到 key_alias 已存在，代表之前建過但 .env 遺失，請看維運手冊「更換金鑰」。"
        }
        if (-not $resp.key) { throw 'LiteLLM 沒有回傳金鑰。' }
        Set-EnvValues @{ OPENWEBUI_LITELLM_KEY = $resp.key }
        Write-Ok '已建立並寫入 .env（OPENWEBUI_LITELLM_KEY）'
    } else {
        Write-Ok '.env 已有 OPENWEBUI_LITELLM_KEY，沿用'
    }

    Write-Step '啟動全部服務（第一次會下載映像檔並建置儀表板，需要幾分鐘）'
    Invoke-Native 'docker compose up（全部）' { docker compose up -d --build }
    $envMap = Read-EnvFile
    $webPort = if ($envMap['OPENWEBUI_PORT']) { $envMap['OPENWEBUI_PORT'] } else { '3000' }
    $dashPort = if ($envMap['DASHBOARD_PORT']) { $envMap['DASHBOARD_PORT'] } else { '3001' }
    Wait-Http "http://127.0.0.1:$webPort/health" 'open-webui' 600
    Wait-Http "http://127.0.0.1:$dashPort/healthz" 'dashboard' 300

    & "$PSScriptRoot\grant-dashboard-readonly.ps1"

    Write-Step '目前狀態'
    docker compose ps

    Write-Host ''
    Write-Host '完成。接下來：' -ForegroundColor Green
    Write-Host "  1. 在主機瀏覽器打開 http://localhost:$webPort ，第一個註冊的帳號就是 Open WebUI 管理者。"
    Write-Host '  2. 依維運手冊「安裝專案選單」安裝 openwebui\functions\project_selector.py。'
    Write-Host '  3. 執行 .\scripts\dashboard-add-user.ps1 建立儀表板管理者帳號。'
    Write-Host "  4. 儀表板：http://localhost:$dashPort"
} finally {
    Pop-Location
}
