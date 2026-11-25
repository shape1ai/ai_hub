<#
.SYNOPSIS
  讓儀表板的唯讀帳號（dashboard_ro）只能讀：LiteLLM 花費紀錄的統計欄位、Open WebUI 的群組名稱（專案清單）。
  不授權讀取對話內容。服務第一次啟動後執行；升級 LiteLLM / Open WebUI 後若儀表板顯示「沒有權限」，再執行一次。
#>
. "$PSScriptRoot\_common.ps1"

Push-Location $Root
try {
    Write-Step '授權儀表板唯讀帳號'
    Assert-Docker

    # 花費紀錄只開放統計需要的欄位（不含 messages / response / proxy_server_request 等可能存放對話內容的欄位）
    $litellmSql = @'
REVOKE ALL ON "LiteLLM_SpendLogs" FROM dashboard_ro;
GRANT SELECT ("startTime", spend, model_group, model, call_type, request_tags, end_user, status) ON "LiteLLM_SpendLogs" TO dashboard_ro;
REVOKE ALL ON "LiteLLM_EndUserTable", "LiteLLM_BudgetTable" FROM dashboard_ro;
'@
    $litellmSql | docker compose exec -T postgres psql -U postgres -d litellm -v ON_ERROR_STOP=1 -q
    if ($LASTEXITCODE -ne 0) { throw 'LiteLLM 資料表授權失敗：LiteLLM 是否已經啟動過一次（資料表才會建立）？' }
    Write-Ok 'LiteLLM：花費紀錄的統計欄位（唯讀）'

    $owuiSql = 'REVOKE ALL ON "group" FROM dashboard_ro; GRANT SELECT (name) ON "group" TO dashboard_ro;'
    $owuiSql | docker compose exec -T postgres psql -U postgres -d openwebui -v ON_ERROR_STOP=1 -q
    if ($LASTEXITCODE -ne 0) { throw 'Open WebUI 群組表授權失敗：Open WebUI 是否已經啟動過一次？' }
    Write-Ok 'Open WebUI：群組名稱（唯讀，不含對話）'
} finally {
    Pop-Location
}
