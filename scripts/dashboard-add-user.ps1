<#
.SYNOPSIS
  建立儀表板帳號（或重設既有帳號的密碼）。密碼在這個視窗輸入，不會顯示、不會存進任何檔案。
  第一個帳號請用 -Role admin；之後可以在儀表板「設定」頁新增其他帳號。

.EXAMPLE
  .\scripts\dashboard-add-user.ps1 -Username admin -Role admin
  .\scripts\dashboard-add-user.ps1 -Username boss -Role viewer
#>
param(
    [Parameter(Mandatory = $true)][string]$Username,
    [ValidateSet('admin', 'viewer')][string]$Role = 'viewer'
)
. "$PSScriptRoot\_common.ps1"

function ConvertTo-Plain([System.Security.SecureString]$Secure) {
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

Push-Location $Root
try {
    Assert-Docker
    Write-Host '密碼至少 8 碼，含 1 個數字與 1 個小寫英文字母。'
    $p1 = ConvertTo-Plain (Read-Host -AsSecureString "請輸入 $Username 的密碼")
    $p2 = ConvertTo-Plain (Read-Host -AsSecureString '再輸入一次')
    if ($p1 -ne $p2) { throw '兩次輸入的密碼不一樣。' }
    $p1 | docker compose exec -T dashboard python -m app.manage add-user $Username --role $Role
    if ($LASTEXITCODE -ne 0) { throw '建立帳號失敗（看上面的錯誤訊息）。' }
} finally {
    $p1 = $null; $p2 = $null
    Pop-Location
}
