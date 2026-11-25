<#
.SYNOPSIS
  備份：兩個資料庫（LiteLLM 花費紀錄、Open WebUI 對話與帳號）、Open WebUI 上傳檔案、儀表板設定、.env 與 LiteLLM 設定。
  自動刪除超過保留天數的舊備份（只刪本腳本建立、名稱為日期時間的資料夾）。

.PARAMETER BackupRoot
  備份放哪裡。預設 C:\ai-hub-backups。建議改成另一顆硬碟；不要放在同仁能存取的共用資料夾或 OneDrive。

.EXAMPLE
  .\scripts\backup.ps1
  .\scripts\backup.ps1 -BackupRoot D:\ai-hub-backups
#>
param(
    [string]$BackupRoot = 'C:\ai-hub-backups',
    [int]$KeepDays = 30
)
. "$PSScriptRoot\_common.ps1"

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$dest = Join-Path $BackupRoot $stamp
$logFile = Join-Path $BackupRoot 'backup.log'

function Write-Log([string]$Message) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $Message"
    Write-Host $line
    Add-Content -Path $logFile -Value $line -Encoding UTF8
}

New-Item -ItemType Directory -Force -Path $dest | Out-Null
Push-Location $Root
try {
    Write-Log "開始備份 → $dest"
    Assert-Docker

    foreach ($db in 'litellm', 'openwebui') {
        Invoke-Native "pg_dump $db" { docker compose exec -T postgres pg_dump -U postgres -Fc -d $db -f "/tmp/$db.dump" }
        Invoke-Native "複製 $db.dump" { docker compose cp "postgres:/tmp/$db.dump" (Join-Path $dest "$db.dump") }
        Invoke-Native "清除暫存 $db.dump" { docker compose exec -T postgres rm -f "/tmp/$db.dump" }
        Write-Log "資料庫 $db 完成"
    }

    # 不備份 cache/（內建的文件搜尋與語音模型約 1 GB，會自動重新下載）
    Invoke-Native '打包 Open WebUI 檔案' { docker compose exec -T open-webui tar czf /tmp/openwebui-data.tgz -C /app/backend/data --exclude=./cache . }
    Invoke-Native '複製 Open WebUI 檔案' { docker compose cp 'open-webui:/tmp/openwebui-data.tgz' (Join-Path $dest 'openwebui-data.tgz') }
    Invoke-Native '清除暫存' { docker compose exec -T open-webui rm -f /tmp/openwebui-data.tgz }
    Write-Log 'Open WebUI 檔案完成'

    Invoke-Native '複製儀表板設定' { docker compose cp 'dashboard:/data/dashboard.sqlite' (Join-Path $dest 'dashboard.sqlite') }
    Write-Log '儀表板設定完成'

    # 還原時需要同一組內部密碼；這份備份資料夾因此要妥善保管
    Copy-Item (Join-Path $Root '.env') (Join-Path $dest 'env.backup')
    Copy-Item (Join-Path $Root 'litellm\config.yaml') (Join-Path $dest 'litellm-config.yaml')
    docker compose images | Out-File -FilePath (Join-Path $dest 'images.txt') -Encoding UTF8

    $size = (Get-ChildItem $dest -Recurse | Measure-Object Length -Sum).Sum / 1MB
    Write-Log ("備份完成，大小 {0:N1} MB" -f $size)

    # 保留最近 $KeepDays 天：只刪除名稱符合 yyyyMMdd-HHmmss 的資料夾
    $cutoff = (Get-Date).AddDays(-$KeepDays)
    Get-ChildItem $BackupRoot -Directory |
        Where-Object { $_.Name -match '^\d{8}-\d{6}$' -and $_.CreationTime -lt $cutoff } |
        ForEach-Object {
            Remove-Item $_.FullName -Recurse -Force -Confirm:$false
            Write-Log "已刪除超過 $KeepDays 天的舊備份 $($_.Name)"
        }
} catch {
    Write-Log "備份失敗：$($_.Exception.Message)"
    exit 1
} finally {
    Pop-Location
}
