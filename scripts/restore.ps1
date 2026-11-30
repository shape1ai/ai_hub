<#
.SYNOPSIS
  從 backup.ps1 建立的備份資料夾還原。會「取代」目前的對話、帳號、花費紀錄與儀表板設定。
  還原前會先自動備份一次目前狀態（放在備份根目錄的 pre-restore-* 資料夾）。

.PARAMETER BackupDir
  要還原的備份資料夾，例如 C:\ai-hub-backups\20261125-123000
  雲端的加密備份（ai-hub-*.zip）先用 scripts\unpack-backup.ps1 解開，再把解開的資料夾給本腳本。

.NOTES
  換新主機還原時：先把備份裡的 env.backup 複製成專案資料夾的 .env，執行一次 scripts\setup.ps1，再執行本腳本。
#>
param(
    [Parameter(Mandatory = $true)][string]$BackupDir,
    [switch]$Force
)
. "$PSScriptRoot\_common.ps1"

if ($BackupDir -like '*.zip') { throw "這是加密的雲端備份，請先解開：.\scripts\unpack-backup.ps1 -Zip `"$BackupDir`"" }
$BackupDir = (Resolve-Path $BackupDir).Path
foreach ($f in 'litellm.dump', 'openwebui.dump', 'openwebui-data.tgz') {
    if (-not (Test-Path (Join-Path $BackupDir $f))) { throw "備份資料夾裡找不到 $f，這不是完整的備份。" }
}

if (-not $Force) {
    Write-Host "即將用 $BackupDir 取代目前的所有資料（對話、帳號、花費紀錄）。" -ForegroundColor Yellow
    $answer = Read-Host '確定要還原請輸入 RESTORE'
    if ($answer -ne 'RESTORE') { Write-Host '已取消。'; exit 1 }
}

Push-Location $Root
try {
    Assert-Docker

    $envBackup = Join-Path $BackupDir 'env.backup'
    if (Test-Path $envBackup) {
        $a = (Get-FileHash $envBackup).Hash
        $b = (Get-FileHash (Join-Path $Root '.env')).Hash
        if ($a -ne $b) {
            Write-Warn2 '備份裡的 .env 和目前的不同。若是換新主機，請先用備份的 env.backup 取代 .env 再執行 setup.ps1。繼續還原資料庫內容。'
        }
    }

    Write-Step '還原前，先備份目前狀態'
    $preRoot = Split-Path $BackupDir -Parent
    & "$PSScriptRoot\backup.ps1" -BackupRoot (Join-Path $preRoot ("pre-restore-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))) -KeepDays 3650 -NoCloud
    if ($LASTEXITCODE -ne 0) { throw '還原前的安全備份失敗，已停止還原（目前資料沒有被動到）。' }

    Write-Step '停止會寫入資料的服務'
    Invoke-Native 'docker compose stop' { docker compose stop open-webui litellm dashboard }
    Invoke-Native 'docker compose up postgres' { docker compose up -d postgres }

    foreach ($pair in @(@('litellm', 'litellm'), @('openwebui', 'openwebui'))) {
        $db = $pair[0]; $owner = $pair[1]
        Write-Step "還原資料庫 $db"
        Invoke-Native "複製 $db.dump" { docker compose cp (Join-Path $BackupDir "$db.dump") "postgres:/tmp/$db.dump" }
        $sql = @"
DROP DATABASE IF EXISTS $db WITH (FORCE);
CREATE DATABASE $db OWNER $owner;
REVOKE ALL ON DATABASE $db FROM PUBLIC;
GRANT CONNECT ON DATABASE $db TO dashboard_ro;
"@
        $sql | docker compose exec -T postgres psql -U postgres -d postgres -v ON_ERROR_STOP=1 -q
        if ($LASTEXITCODE -ne 0) { throw "重建資料庫 $db 失敗。" }
        'GRANT USAGE ON SCHEMA public TO dashboard_ro;' | docker compose exec -T postgres psql -U postgres -d $db -v ON_ERROR_STOP=1 -q
        Invoke-Native "pg_restore $db" { docker compose exec -T postgres pg_restore -U postgres --no-owner --role=$owner -d $db "/tmp/$db.dump" }
        Invoke-Native '清除暫存' { docker compose exec -T postgres rm -f "/tmp/$db.dump" }
        Write-Ok "$db 已還原"
    }

    Write-Step '還原 Open WebUI 檔案'
    $mount = "${BackupDir}:/restore:ro"
    Invoke-Native '解壓 Open WebUI 檔案' {
        # 保留 cache/（可重新下載的模型，備份裡沒有），其他全部換成備份的內容
        docker compose run --rm --no-deps -v $mount --entrypoint sh open-webui -c 'find /app/backend/data -mindepth 1 -maxdepth 1 ! -name cache -exec rm -rf {} + && tar xzf /restore/openwebui-data.tgz -C /app/backend/data'
    }
    Write-Ok 'Open WebUI 檔案已還原'

    if (Test-Path (Join-Path $BackupDir 'dashboard.sqlite')) {
        Invoke-Native '還原儀表板設定' {
            docker compose run --rm --no-deps -v $mount --entrypoint sh dashboard -c 'cp /restore/dashboard.sqlite /data/dashboard.sqlite'
        }
        Write-Ok '儀表板設定已還原'
    }

    Write-Step '重新啟動全部服務'
    Invoke-Native 'docker compose up' { docker compose up -d }
    & "$PSScriptRoot\grant-dashboard-readonly.ps1"
    Write-Host ''
    Write-Host '還原完成。請登入 Open WebUI 與儀表板，確認對話與花費紀錄都在。' -ForegroundColor Green
} finally {
    Pop-Location
}
