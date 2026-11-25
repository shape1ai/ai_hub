<#
.SYNOPSIS
  階段 1：只讀檢查主機是否適合架設（不會改任何設定）。
#>
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

function Show([string]$Name, [string]$Value, [string]$Level = 'ok') {
    $color = @{ ok = 'Green'; warn = 'Yellow'; bad = 'Red'; info = 'Gray' }[$Level]
    Write-Host ("{0,-22} {1}" -f $Name, $Value) -ForegroundColor $color
}

$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
Show '作業系統' "$($os.Caption) (build $($os.BuildNumber))" $(if ($os.Caption -match 'Windows 11') { 'ok' } else { 'warn' })
Show '電腦型號' "$($cs.Manufacturer) $($cs.Model)" 'info'
$ramGb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
Show '記憶體' "$ramGb GB" $(if ($ramGb -ge 16) { 'ok' } elseif ($ramGb -ge 8) { 'warn' } else { 'bad' })

$c = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'"
$freeGb = [math]::Round($c.FreeSpace / 1GB, 1)
Show 'C: 可用空間' "$freeGb GB" $(if ($freeGb -ge 50) { 'ok' } elseif ($freeGb -ge 20) { 'warn' } else { 'bad' })
Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Where-Object { $_.DeviceID -ne 'C:' } | ForEach-Object {
    Show "其他硬碟 $($_.DeviceID)" ("{0:N1} GB 可用（可放備份）" -f ($_.FreeSpace / 1GB)) 'info'
}

$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$hv = (Get-CimInstance Win32_ComputerSystem).HypervisorPresent
if ($hv) { Show '虛擬化' '已啟用（Hypervisor 執行中）' }
elseif ($cpu.VirtualizationFirmwareEnabled) { Show '虛擬化' 'BIOS 已開啟' }
else { Show '虛擬化' '看起來沒開，可能要進 BIOS 開啟 SVM / VT-x' 'bad' }

$wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
if ($wsl) {
    $status = (& wsl.exe --status 2>$null) -join ' '
    $status = $status -replace "`0", ''
    Show 'WSL' $(if ($status) { $status.Substring(0, [Math]::Min(80, $status.Length)) } else { '已安裝（狀態未知）' }) 'info'
} else { Show 'WSL' '未安裝（Docker Desktop 安裝時會處理）' 'warn' }

$docker = Get-Command docker -ErrorAction SilentlyContinue
if ($docker) {
    $ver = & docker version --format '{{.Server.Version}}' 2>$null
    if ($LASTEXITCODE -eq 0) { Show 'Docker' "已安裝並執行中（Engine $ver）" } else { Show 'Docker' '已安裝但沒有在執行' 'warn' }
} else { Show 'Docker' '未安裝（階段 1 要安裝 Docker Desktop）' 'warn' }

foreach ($port in 3000, 3001, 4000) {
    $used = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
    if ($used) {
        $p = Get-Process -Id ($used | Select-Object -First 1).OwningProcess -ErrorAction SilentlyContinue
        Show "連接埠 $port" "已被佔用（$($p.ProcessName)）" 'warn'
    } else { Show "連接埠 $port" '可用' }
}

$ac = (powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE) -join "`n"
if ($ac -match 'Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)') {
    $min = [Convert]::ToInt32($Matches[1], 16) / 60
    Show '插電時睡眠' $(if ($min -eq 0) { '永不' } else { "$min 分鐘後（階段 1 要改成永不，改前先問）" }) $(if ($min -eq 0) { 'ok' } else { 'warn' })
} else { Show '插電時睡眠' '無法判斷（可能是中文介面，請到 設定 → 系統 → 電源 確認）' 'info' }

$here = (Get-Location).Path
if ($here -match 'OneDrive') {
    Show '工作資料夾' "$here 在 OneDrive 裡：.env 會被同步上雲，建議改放 C:\ai-hub" 'bad'
} else { Show '工作資料夾' $here }
