<#
.SYNOPSIS
  Windows 防火牆：只讓「同一個區域網路」的電腦連到 Open WebUI（3000）與儀表板（3001）。
  LiteLLM（4000）與資料庫不開放。需要系統管理員權限（會跳出 UAC 視窗）。
  -Remove 會刪除這條規則（關閉對同仁開放）。

.EXAMPLE
  .\scripts\open-firewall.ps1
  .\scripts\open-firewall.ps1 -Remove
#>
param([switch]$Remove)

$RuleName = 'AI Hub - Open WebUI 3000 與儀表板 3001（僅區域網路）'

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    if ($Remove) { $argList += ' -Remove' }
    $p = Start-Process powershell.exe -Verb RunAs -ArgumentList $argList -Wait -PassThru
    exit $p.ExitCode
}

try {
    Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction Stop
    if (-not $Remove) {
        New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Action Allow -Protocol TCP `
            -LocalPort 3000, 3001 -RemoteAddress LocalSubnet -Profile Any `
            -Description '由 C:\ai-hub\scripts\open-firewall.ps1 建立。只允許同一區域網路連到 AI Hub。' -ErrorAction Stop | Out-Null
    }
    exit 0
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    Start-Sleep -Seconds 10
    exit 1
}
