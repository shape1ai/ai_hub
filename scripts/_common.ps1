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
