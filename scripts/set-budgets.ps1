<#
.SYNOPSIS
  階段 3：設定「每人每月預算」（LiteLLM 開源版的 end user / customer 預算）。超過就擋下。
  ※ 必須實測：用極低金額測一位測試同仁，確認超額真的會被擋、下個週期會重置。

.PARAMETER PersonMonthlyUsd
  所有同仁的預設每人預算（美元）。會建立／更新 LiteLLM 預算「ai-hub-default-person」，
  並在 litellm\config.yaml 開啟 max_end_user_budget_id，然後重啟 litellm。

.PARAMETER User / UserMonthlyUsd
  個別同仁（Open WebUI 登入 email）的專屬預算，蓋過預設值。

.PARAMETER Duration
  預算重置週期，預設 30d（每 30 天，不是日曆月）。

.EXAMPLE
  .\scripts\set-budgets.ps1 -PersonMonthlyUsd 10
.EXAMPLE
  .\scripts\set-budgets.ps1 -User amy@example.com -UserMonthlyUsd 30
#>
param(
    [double]$PersonMonthlyUsd = -1,
    [string]$User = '',
    [double]$UserMonthlyUsd = -1,
    [string]$Duration = '30d'
)
. "$PSScriptRoot\_common.ps1"

$DefaultBudgetId = 'ai-hub-default-person'

if ($PersonMonthlyUsd -lt 0 -and -not $User) {
    Write-Host '請指定 -PersonMonthlyUsd，或 -User 與 -UserMonthlyUsd。用 Get-Help .\scripts\set-budgets.ps1 -Detailed 看說明。'
    exit 1
}

Push-Location $Root
try {
    Assert-Docker
    Wait-Http 'http://127.0.0.1:4000/health/liveliness' 'litellm' 60

    if ($PersonMonthlyUsd -ge 0) {
        Write-Step "預設每人預算：$PersonMonthlyUsd 美元 / $Duration"
        $body = @{ budget_id = $DefaultBudgetId; max_budget = $PersonMonthlyUsd; budget_duration = $Duration }
        try {
            $null = Invoke-LiteLLM 'Post' '/budget/new' $body
            Write-Ok '已建立預算'
        } catch {
            $null = Invoke-LiteLLM 'Post' '/budget/update' $body
            Write-Ok '已更新預算'
        }

        $configPath = Join-Path $Root 'litellm\config.yaml'
        $text = [System.IO.File]::ReadAllText($configPath)
        $commented = "  # max_end_user_budget_id: $DefaultBudgetId"
        $enabled = "  max_end_user_budget_id: $DefaultBudgetId"
        if ($text.Contains($commented)) {
            [System.IO.File]::WriteAllText($configPath, $text.Replace($commented, $enabled), $Utf8NoBom)
            Write-Ok '已在 litellm\config.yaml 開啟預設每人預算，重啟 litellm'
            Invoke-Native 'docker compose restart litellm' { docker compose restart litellm }
            Wait-Http 'http://127.0.0.1:4000/health/liveliness' 'litellm' 300
        } elseif ($text.Contains($enabled)) {
            Write-Ok 'config.yaml 已經開啟預設每人預算（預算快取約 60 秒後生效）'
        } else {
            Write-Warn2 "在 config.yaml 找不到 max_end_user_budget_id 那一行，請手動確認 litellm_settings 底下有：max_end_user_budget_id: $DefaultBudgetId"
        }
    }

    if ($User) {
        if ($UserMonthlyUsd -lt 0) { throw '請同時指定 -UserMonthlyUsd。' }
        Write-Step "個人預算：$User → $UserMonthlyUsd 美元 / $Duration"
        try {
            $null = Invoke-LiteLLM 'Post' '/customer/new' @{ user_id = $User; max_budget = $UserMonthlyUsd; budget_duration = $Duration }
            Write-Ok '已建立'
        } catch {
            $null = Invoke-LiteLLM 'Post' '/customer/update' @{ user_id = $User; max_budget = $UserMonthlyUsd }
            Write-Ok '已更新金額（重置週期沿用原設定）'
        }
    }
} finally {
    Pop-Location
}
