<#
.SYNOPSIS
  設定雲端備份：每天的備份另做一份 AES-256 加密 zip，放進「公司」OneDrive 的「AI Hub 備份」資料夾。

.DESCRIPTION
  * 只接受公司（工作或學校）帳號的 OneDrive；個人 OneDrive 不行。請先在這台主機的 OneDrive 登入公司帳號。
  * 加密密碼由本腳本產生，只在這個視窗顯示一次。請立刻存進密碼管理器，並交一份給老闆保管。
    忘了密碼，雲端備份就打不開（本機的備份不受影響）。
  * 密碼存在 .env 的 BACKUP_ZIP_PASSWORD（每天的自動備份要用）。已經設定過的話，預設沿用舊密碼。
  * 設定完會立刻備份一次，確認加密檔有上傳到 OneDrive。
  * 請由管理者親自在 PowerShell 視窗執行（不要讓 AI 助手代跑，因為密碼會顯示在畫面上）。

.PARAMETER CloudDir
  不用公司 OneDrive，改放到指定資料夾（例如公司 NAS）。

.PARAMETER NewPassword
  換一組新密碼（之前的加密備份仍要用舊密碼開）。

.PARAMETER Off
  關閉雲端備份（已經在雲端的檔案不會刪除）。

.EXAMPLE
  .\scripts\set-cloud-backup.ps1
  .\scripts\set-cloud-backup.ps1 -NewPassword
  .\scripts\set-cloud-backup.ps1 -Off
#>
param(
    [string]$CloudDir,
    [switch]$NewPassword,
    [switch]$Off
)
. "$PSScriptRoot\_common.ps1"

if ($Off) {
    Set-EnvValues @{ BACKUP_CLOUD_DIR = '' }
    Write-Ok '已關閉雲端備份。之後只做本機備份（儀表板會提醒「雲端備份還沒設定」）。'
    exit 0
}

Write-Step '1. 找雲端備份資料夾'
if (-not $CloudDir) {
    $od = Get-CompanyOneDrive
    if (-not $od) {
        Write-Fail '這台主機的 OneDrive 沒有登入公司帳號。'
        Write-Host '    請點右下角工作列的 OneDrive 雲朵圖示 → 設定 → 帳戶 → 新增帳戶，用公司帳號登入，等它出現「OneDrive - 公司名稱」資料夾後再執行一次。'
        exit 1
    }
    $CloudDir = Join-Path $od.Folder 'AI Hub 備份'
    Write-Ok "公司 OneDrive：$($od.Folder)"
}
New-Item -ItemType Directory -Force -Path $CloudDir | Out-Null
Write-Ok "加密備份會放在：$CloudDir"

Write-Step '2. 加密密碼'
$envMap = Read-EnvFile
$password = $envMap['BACKUP_ZIP_PASSWORD']
$isNew = $false
if (-not $password -or $NewPassword) {
    $password = New-BackupPassword
    $isNew = $true
}
Set-EnvValues @{ BACKUP_CLOUD_DIR = $CloudDir; BACKUP_ZIP_PASSWORD = $password }
if ($isNew) {
    Write-Host ''
    Write-Host '    雲端備份的密碼（只顯示這一次）：' -ForegroundColor Yellow
    Write-Host ''
    Write-Host "        $password" -ForegroundColor White
    Write-Host ''
    Write-Host '    請現在就把它存進密碼管理器，並交一份給老闆保管。' -ForegroundColor Yellow
    Write-Host '    沒有這組密碼，OneDrive 上的備份就打不開。' -ForegroundColor Yellow
    Write-Host ''
    do { $answer = Read-Host '    存好了請輸入 OK' } while ($answer -ne 'OK')
    Clear-Host
} else {
    Write-Ok '沿用 .env 裡原本的密碼（要換新的：加 -NewPassword）'
}

Write-Step '3. 立刻備份一次'
& "$PSScriptRoot\backup.ps1"
if ($LASTEXITCODE -ne 0) { Write-Fail '備份沒有成功，請看上面的訊息。'; exit 1 }
Write-Host ''
Write-Host "雲端備份已設定。之後每天的自動備份都會在 $CloudDir 放一份加密 zip，保留 30 天。" -ForegroundColor Green
