<#
.SYNOPSIS
  把雲端的加密備份（ai-hub-yyyyMMdd-HHmmss.zip）解開成一般的備份資料夾，之後就能用 restore.ps1 還原。

.DESCRIPTION
  * 密碼：這台主機的 .env 有 BACKUP_ZIP_PASSWORD 就直接用；沒有（例如換新主機）會請你輸入，輸入時畫面不顯示。
  * 解開到 C:\ai-hub-backups\<日期時間>（或 -OutDir 指定的資料夾），裡面有 env.backup、兩個資料庫檔等。
  * 也可以用 7-Zip 或 WinRAR 直接打開這個 zip（輸入同一組密碼）。

.EXAMPLE
  .\scripts\unpack-backup.ps1 -Zip "C:\Users\me\OneDrive - 公司\AI Hub 備份\ai-hub-20261201-123002.zip"
#>
param(
    [Parameter(Mandatory = $true)][string]$Zip,
    [string]$OutDir
)
. "$PSScriptRoot\_common.ps1"

$Zip = (Resolve-Path $Zip).Path
if (-not $OutDir) {
    $name = [IO.Path]::GetFileNameWithoutExtension($Zip) -replace '^ai-hub-', ''
    $OutDir = Join-Path 'C:\ai-hub-backups' $name
}
if ((Test-Path $OutDir) -and @(Get-ChildItem $OutDir -Force).Count -gt 0) {
    throw "$OutDir 已經存在而且不是空的。請改用 -OutDir 指定一個新資料夾。"
}

$password = (Read-EnvFile)['BACKUP_ZIP_PASSWORD']
$tried = $false
while ($true) {
    if (-not $password -or $tried) {
        $secure = Read-Host '請輸入雲端備份的密碼（20 個英數字，含 3 個 -）' -AsSecureString
        $password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)).Trim()
    }
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    try {
        Invoke-Tar @('-x', '--passphrase', $password, '-f', $Zip, '-C', $OutDir) '解開加密備份' | Out-Null
        break
    } catch {
        Get-ChildItem $OutDir -Force | Remove-Item -Recurse -Force -Confirm:$false
        if ($_.Exception.Message -notmatch 'passphrase') { throw }
        Write-Fail '密碼不對，請再輸入一次（按 Ctrl+C 放棄）。'
        $tried = $true
    }
}

foreach ($f in 'litellm.dump', 'openwebui.dump', 'openwebui-data.tgz', 'env.backup') {
    if (-not (Test-Path (Join-Path $OutDir $f))) { throw "解開了，但裡面找不到 $f，這不是完整的備份。" }
}
Write-Ok "已解開到 $OutDir"
Write-Host "    還原：.\scripts\restore.ps1 -BackupDir `"$OutDir`""
Write-Host '    換新主機：先把裡面的 env.backup 複製成專案資料夾的 .env，執行 .\scripts\setup.ps1，再還原。'
