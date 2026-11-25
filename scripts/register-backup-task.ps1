<#
.SYNOPSIS
  在 Windows「工作排程器」建立每日自動備份（目前登入的 Windows 帳號，登入時才執行——Docker Desktop 本來就要登入後才會啟動）。
  ※ 這會改動系統排程設定，執行前請先確認。

.EXAMPLE
  .\scripts\register-backup-task.ps1 -At 12:30 -BackupRoot D:\ai-hub-backups
#>
param(
    [string]$At = '12:30',
    [string]$BackupRoot = 'C:\ai-hub-backups',
    [string]$TaskName = 'AI Hub 每日備份'
)
. "$PSScriptRoot\_common.ps1"

$script = Join-Path $PSScriptRoot 'backup.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`" -BackupRoot `"$BackupRoot`"" `
    -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description '備份 AI Hub 的資料庫與檔案，保留 30 天（scripts\backup.ps1）' -Force | Out-Null
Write-Ok "已建立排程「$TaskName」：每天 $At，備份到 $BackupRoot"
Write-Host '    主機當時沒開機的話，會在下次登入後補做（StartWhenAvailable）。'
