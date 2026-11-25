<#
.SYNOPSIS
  建立 .env，並自動產生所有「內部密碼」。不會碰 OpenAI / Gemini 金鑰，也不會覆寫已經有值的項目。
.EXAMPLE
  .\scripts\init-env.ps1
#>
. "$PSScriptRoot\_common.ps1"

Write-Step '準備 .env'
if (-not (Test-Path $EnvPath)) {
    Copy-Item $EnvExamplePath $EnvPath
    Write-Ok '已從 .env.example 建立 .env'
} else {
    Write-Ok '.env 已存在，只補上空白的內部密碼'
}

$envMap = Read-EnvFile
$generated = @{}
$plain = 'POSTGRES_PASSWORD', 'LITELLM_DB_PASSWORD', 'OPENWEBUI_DB_PASSWORD', 'DASHBOARD_DB_PASSWORD', 'WEBUI_SECRET_KEY', 'DASHBOARD_SECRET_KEY'
foreach ($k in $plain) {
    if ([string]::IsNullOrWhiteSpace($envMap[$k])) { $generated[$k] = New-Secret 32 }
}
foreach ($k in 'LITELLM_MASTER_KEY', 'LITELLM_SALT_KEY') {
    if ([string]::IsNullOrWhiteSpace($envMap[$k])) { $generated[$k] = 'sk-' + (New-Secret 32) }
}

if ($generated.Count -gt 0) {
    Set-EnvValues $generated
    Write-Ok ("已產生：" + (($generated.Keys | Sort-Object) -join ', '))
} else {
    Write-Ok '內部密碼都已經有值，沒有變更'
}

$envMap = Read-EnvFile
$missing = @()
if ([string]::IsNullOrWhiteSpace($envMap['OPENAI_API_KEY'])) { $missing += 'OPENAI_API_KEY' }
if ([string]::IsNullOrWhiteSpace($envMap['GEMINI_API_KEY'])) { $missing += 'GEMINI_API_KEY' }
if ($missing.Count -gt 0) {
    Write-Warn2 ("還沒有填：" + ($missing -join ', ') + "。請用記事本打開 $EnvPath 親手貼上（沒填的那一家模型會無法使用）。")
} else {
    Write-Ok '兩家供應商金鑰都已填寫'
}
Write-Host ''
Write-Host '提醒：.env 裡有所有密碼，不要寄出、不要上傳、不要放到共用資料夾。' -ForegroundColor Yellow
