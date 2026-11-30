<#
.SYNOPSIS
  備份：兩個資料庫（LiteLLM 花費紀錄、Open WebUI 對話與帳號）、Open WebUI 上傳檔案、儀表板設定、.env 與 LiteLLM 設定。
  自動刪除超過保留天數的舊備份（只刪本腳本建立、名稱為日期時間的資料夾／檔案）。

.DESCRIPTION
  1. 本機備份：一個沒加密的資料夾，放在 -BackupRoot（預設 C:\ai-hub-backups）。
  2. 雲端備份（.env 有設定 BACKUP_CLOUD_DIR 才做）：把同一份備份做成 AES-256 加密 zip，放進公司 OneDrive 的資料夾，
     確認解得開、內容和本機備份一模一樣，再等 OneDrive 上傳完成。密碼是 .env 的 BACKUP_ZIP_PASSWORD。
     設定方法：.\scripts\set-cloud-backup.ps1
  3. 結果寫進儀表板（管理者在總覽頁會看到「備份」提醒）。

.PARAMETER BackupRoot
  本機備份放哪裡。預設 C:\ai-hub-backups。不要放在同仁能存取的共用資料夾或 OneDrive（這份沒有加密）。

.PARAMETER NoCloud
  只做本機備份，也不更新儀表板上的備份狀態（restore.ps1 還原前的安全備份用這個）。

.EXAMPLE
  .\scripts\backup.ps1
  .\scripts\backup.ps1 -BackupRoot D:\ai-hub-backups
#>
param(
    [string]$BackupRoot = 'C:\ai-hub-backups',
    [int]$KeepDays = 30,
    [switch]$NoCloud
)
. "$PSScriptRoot\_common.ps1"

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$dest = Join-Path $BackupRoot $stamp
$logFile = Join-Path $BackupRoot 'backup.log'
$statusFile = Join-Path $BackupRoot 'backup-status.json'
$cutoff = (Get-Date).AddDays(-$KeepDays)

function Write-Log([string]$Message) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $Message"
    Write-Host $line
    Add-Content -Path $logFile -Value $line -Encoding UTF8
}

function Get-Now { Get-Date -Format 'yyyy-MM-ddTHH:mm:sszzz' }

function Save-Status([hashtable]$Changes) {
    # 儀表板讀 /data/backup-status.json；本機也留一份，下次合併用
    if ($NoCloud) { return }
    $status = [ordered]@{}
    if (Test-Path $statusFile) {
        try { (Get-Content $statusFile -Raw -Encoding UTF8 | ConvertFrom-Json).psobject.Properties | ForEach-Object { $status[$_.Name] = $_.Value } } catch { }
    }
    foreach ($k in $Changes.Keys) { $status[$k] = $Changes[$k] }
    $status['updated_at'] = Get-Now
    [System.IO.File]::WriteAllText($statusFile, ($status | ConvertTo-Json), $script:Utf8NoBom)
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & docker compose cp $statusFile 'dashboard:/data/backup-status.json' 2>$null | Out-Null } finally { $ErrorActionPreference = $prev }
    if ($LASTEXITCODE -ne 0) { Write-Log '（儀表板沒有在執行，備份狀態這次沒有更新到儀表板）' }
}

function Get-TreeHashes([string]$Dir) {
    $map = @{}
    Get-ChildItem $Dir -Recurse -File | ForEach-Object {
        $map[$_.FullName.Substring($Dir.Length).TrimStart('\')] = (Get-FileHash $_.FullName -Algorithm SHA256).Hash
    }
    return $map
}

function Copy-ToCloud([string]$CloudDir, [string]$Password) {
    if (-not $Password -or $Password.Length -lt 12) { throw '.env 的 BACKUP_ZIP_PASSWORD 沒有設定。請執行 .\scripts\set-cloud-backup.ps1。' }
    if (-not (Test-Path $CloudDir)) { throw "找不到雲端備份資料夾 $CloudDir。主機上的 OneDrive 是否還登入著公司帳號？" }

    # 先在本機做好、驗證過，再一次搬進 OneDrive，OneDrive 才不會上傳到做一半的檔案
    $partial = Join-Path $BackupRoot "$stamp.zip.partial"
    $verify = Join-Path $BackupRoot "verify-$stamp"
    try {
        Invoke-Tar @('-c', '--format', 'zip', '--options', 'zip:encryption=aes256', '--passphrase', $Password, '-f', $partial, '-C', $dest, '.') '加密壓縮' | Out-Null
        New-Item -ItemType Directory -Force -Path $verify | Out-Null
        Invoke-Tar @('-x', '--passphrase', $Password, '-f', $partial, '-C', $verify) '解壓驗證' | Out-Null
        $a = Get-TreeHashes $dest; $b = Get-TreeHashes $verify
        $diff = @($a.Keys | Where-Object { $b[$_] -ne $a[$_] }) + @($b.Keys | Where-Object { -not $a.ContainsKey($_) })
        if ($diff.Count -gt 0 -or $a.Count -eq 0) { throw "加密檔解開後和本機備份不一樣：$($diff -join '、')" }
        $target = Join-Path $CloudDir "ai-hub-$stamp.zip"
        Move-Item $partial $target
    } finally {
        Remove-Item $verify -Recurse -Force -Confirm:$false -ErrorAction SilentlyContinue
        Remove-Item $partial -Force -Confirm:$false -ErrorAction SilentlyContinue
    }
    Write-Log ("加密備份已放進 {0}（{1:N1} MB，已驗證解得開且內容相同）" -f $target, ((Get-Item $target).Length / 1MB))

    # 雲端也只留 $KeepDays 天（刪掉的會先進 OneDrive 資源回收筒）
    Get-ChildItem $CloudDir -File -Filter 'ai-hub-*.zip' | ForEach-Object {
        if ($_.Name -match '^ai-hub-(\d{8})-\d{6}\.zip$' -and [datetime]::ParseExact($Matches[1], 'yyyyMMdd', $null) -lt $cutoff) {
            Remove-Item $_.FullName -Force -Confirm:$false
            Write-Log "已刪除超過 $KeepDays 天的雲端備份 $($_.Name)"
        }
    }

    # 等 OneDrive 上傳（約 2 MB，通常幾秒）
    $state = 'unknown'
    for ($i = 0; $i -lt 36; $i++) {
        $state = Get-OneDriveSyncState $target
        if ($state -ne 'pending') { break }
        Start-Sleep -Seconds 5
    }
    $stuck = @(Get-ChildItem $CloudDir -File -Filter 'ai-hub-*.zip' |
        Where-Object { $_.FullName -ne $target -and (Get-OneDriveSyncState $_.FullName) -eq 'pending' }).Count
    switch ($state) {
        'uploaded' {
            Write-Log '已上傳到 OneDrive'
            $msg = $null; if ($stuck) { $msg = "另有 $stuck 份較早的備份還沒上傳" }
            return @{ cloud = 'uploaded'; cloud_ok_at = (Get-Now); cloud_file = (Split-Path $target -Leaf); cloud_message = $msg }
        }
        'pending' {
            Write-Log '3 分鐘內還沒上傳到 OneDrive（請確認 OneDrive 已登入、沒有暫停同步）'
            return @{ cloud = 'pending'; cloud_file = (Split-Path $target -Leaf); cloud_message = '最近一份加密備份放進 OneDrive 資料夾 3 分鐘後仍未上傳' }
        }
        default {
            # 資料夾不在 OneDrive 裡（例如 NAS），沒有「上傳」這回事
            Write-Log '已複製（這個資料夾不是 OneDrive，不檢查上傳狀態）'
            return @{ cloud = 'copied'; cloud_ok_at = (Get-Now); cloud_file = (Split-Path $target -Leaf); cloud_message = $null }
        }
    }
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
    $status = @{ local_ok_at = (Get-Now); local_error = $null; local_dir = $dest }

    # 保留最近 $KeepDays 天：只刪除名稱符合 yyyyMMdd-HHmmss 的資料夾
    Get-ChildItem $BackupRoot -Directory |
        Where-Object { $_.Name -match '^\d{8}-\d{6}$' -and $_.CreationTime -lt $cutoff } |
        ForEach-Object {
            Remove-Item $_.FullName -Recurse -Force -Confirm:$false
            Write-Log "已刪除超過 $KeepDays 天的舊備份 $($_.Name)"
        }

    if (-not $NoCloud) {
        $envMap = Read-EnvFile
        $cloudDir = $envMap['BACKUP_CLOUD_DIR']
        if (-not $cloudDir) {
            $status['cloud'] = 'off'; $status['cloud_message'] = $null
        } else {
            try {
                $cloud = Copy-ToCloud $cloudDir $envMap['BACKUP_ZIP_PASSWORD']
                foreach ($k in $cloud.Keys) { $status[$k] = $cloud[$k] }
            } catch {
                Write-Log "雲端備份失敗：$($_.Exception.Message)"
                $status['cloud'] = 'error'; $status['cloud_message'] = $_.Exception.Message
            }
        }
    }
    Save-Status $status
    if ($status['cloud'] -eq 'error') { exit 1 }
} catch {
    Write-Log "備份失敗：$($_.Exception.Message)"
    Save-Status @{ local_error = $_.Exception.Message; local_failed_at = (Get-Now) }
    exit 1
} finally {
    Pop-Location
}
