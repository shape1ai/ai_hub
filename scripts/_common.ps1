# 共用函式：其他腳本用 . "$PSScriptRoot\_common.ps1" 載入。
# 適用 Windows PowerShell 5.1。所有腳本都不會印出金鑰或密碼。

$ErrorActionPreference = 'Stop'
$script:Root = Split-Path -Parent $PSScriptRoot
$script:EnvPath = Join-Path $script:Root '.env'
$script:EnvExamplePath = Join-Path $script:Root '.env.example'
$script:Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# 讓傳給 docker 的文字（例如密碼）用 UTF-8
$OutputEncoding = $script:Utf8NoBom
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

function Write-Step([string]$Message) { Write-Host ''; Write-Host "==> $Message" -ForegroundColor Cyan }
function Write-Ok([string]$Message) { Write-Host "    [OK] $Message" -ForegroundColor Green }
function Write-Warn2([string]$Message) { Write-Host "    [注意] $Message" -ForegroundColor Yellow }
function Write-Fail([string]$Message) { Write-Host "    [失敗] $Message" -ForegroundColor Red }

function Read-EnvFile {
    $map = @{}
    if (Test-Path $script:EnvPath) {
        foreach ($line in [System.IO.File]::ReadAllLines($script:EnvPath)) {
            if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') {
                $map[$Matches[1]] = $Matches[2].Trim()
            }
        }
    }
    return $map
}

function Set-EnvValues([hashtable]$Values) {
    # 只改指定的那幾行，其他內容（含註解）原樣保留；寫成不含 BOM 的 UTF-8，docker compose 才讀得懂
    $lines = New-Object System.Collections.Generic.List[string]
    if (Test-Path $script:EnvPath) { $lines.AddRange([string[]][System.IO.File]::ReadAllLines($script:EnvPath)) }
    $done = @{}
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=') {
            $k = $Matches[1]
            if ($Values.ContainsKey($k)) { $lines[$i] = "$k=$($Values[$k])"; $done[$k] = $true }
        }
    }
    foreach ($k in $Values.Keys) { if (-not $done.ContainsKey($k)) { $lines.Add("$k=$($Values[$k])") } }
    [System.IO.File]::WriteAllLines($script:EnvPath, $lines, $script:Utf8NoBom)
}

function New-Secret([int]$Bytes = 32) {
    $buffer = New-Object byte[] $Bytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buffer) } finally { $rng.Dispose() }
    return -join ($buffer | ForEach-Object { $_.ToString('x2') })
}

function Assert-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw '找不到 docker 指令。請先完成階段 1：安裝 Docker Desktop。'
    }
    # PowerShell 5.1 在 Stop 模式下轉向原生程式的錯誤輸出會直接中斷，這裡暫時放寬
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $null = & docker info --format '{{.ServerVersion}}' 2>$null } finally { $ErrorActionPreference = $prev }
    if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop 沒有在執行。請先打開 Docker Desktop，等左下角顯示 Engine running 再試一次。' }
}

function Invoke-Native([string]$What, [scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What 失敗（結束代碼 $LASTEXITCODE）。" }
}

function ConvertTo-NativeArg([string]$Value) {
    # Windows 命令列的引號規則（PowerShell 5.1 自己處理含 " 的參數會出錯）
    if ($Value -and $Value -notmatch '[\s"]') { return $Value }
    $v = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $v = [regex]::Replace($v, '(\\+)$', '$1$1')
    return '"' + $v + '"'
}

function Invoke-Tar([string[]]$Arguments, [string]$What) {
    # 用 Windows 內建的 tar.exe（libarchive）建立／解開 AES-256 加密 zip，不必另外安裝軟體。
    # 參數裡可能有密碼，所以不印出參數，錯誤訊息也只顯示 tar 的輸出。
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = Join-Path $env:SystemRoot 'System32\tar.exe'
    $psi.Arguments = ($Arguments | ForEach-Object { ConvertTo-NativeArg $_ }) -join ' '
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $p = [System.Diagnostics.Process]::Start($psi)
    $stdout = $p.StandardOutput.ReadToEndAsync()
    $stderr = $p.StandardError.ReadToEnd()
    $p.WaitForExit()
    if ($p.ExitCode -ne 0) { throw "$What 失敗：$($stderr.Trim())" }
    return $stdout.Result
}

function Get-CompanyOneDrive {
    # 只找「公司或學校帳號」的 OneDrive（登錄檔 Accounts\Business*），不會用個人 OneDrive
    $root = 'HKCU:\Software\Microsoft\OneDrive\Accounts'
    if (-not (Test-Path $root)) { return $null }
    foreach ($k in Get-ChildItem $root | Where-Object { $_.PSChildName -like 'Business*' }) {
        $p = Get-ItemProperty $k.PSPath
        if ($p.UserFolder -and (Test-Path $p.UserFolder)) { return [pscustomobject]@{ Folder = $p.UserFolder; Email = $p.UserEmail } }
    }
    return $null
}

function Get-OneDriveSyncState([string]$Path) {
    # 'uploaded'＝已上傳；'pending'＝還在等上傳；'unknown'＝不在 OneDrive 資料夾或讀不到
    try {
        $item = (New-Object -ComObject Shell.Application).NameSpace((Split-Path $Path -Parent)).ParseName((Split-Path $Path -Leaf))
        switch ([int]$item.ExtendedProperty('System.StorageProviderState')) {
            2 { return 'uploaded' }   # 已同步（實測：新檔案先是 4，上傳完變成 2）
            4 { return 'pending' }
            default { return 'unknown' }
        }
    } catch { return 'unknown' }
}

function New-BackupPassword {
    # 20 個英數字（去掉容易看錯的 0 O 1 l I），每 5 個一組：約 115 位元，不怕暴力破解，也不會有引號問題
    $chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
    $limit = 256 - (256 % $chars.Length)  # 丟掉會造成偏差的位元組
    $picked = New-Object System.Text.StringBuilder
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $one = New-Object byte[] 1
        while ($picked.Length -lt 20) {
            $rng.GetBytes($one)
            if ($one[0] -lt $limit) { [void]$picked.Append($chars[$one[0] % $chars.Length]) }
        }
    } finally { $rng.Dispose() }
    $s = $picked.ToString()
    return ($s.Substring(0, 5), $s.Substring(5, 5), $s.Substring(10, 5), $s.Substring(15, 5)) -join '-'
}

function Wait-Http([string]$Url, [string]$Name, [int]$TimeoutSeconds = 300) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5
            if ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300) { Write-Ok "$Name 已就緒"; return }
        } catch { }
        Start-Sleep -Seconds 5
    }
    throw "$Name 在 $TimeoutSeconds 秒內沒有就緒。請執行 docker compose logs $Name 查看原因。"
}

function Invoke-LiteLLM([string]$Method, [string]$Path, $Body = $null) {
    $envMap = Read-EnvFile
    $headers = @{ Authorization = "Bearer $($envMap['LITELLM_MASTER_KEY'])" }
    $params = @{ Method = $Method; Uri = "http://127.0.0.1:4000$Path"; Headers = $headers; UseBasicParsing = $true; TimeoutSec = 30 }
    if ($null -ne $Body) {
        $params['ContentType'] = 'application/json; charset=utf-8'
        $params['Body'] = [System.Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 6 -Compress))
    }
    return Invoke-RestMethod @params
}
