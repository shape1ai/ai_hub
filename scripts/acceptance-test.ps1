<#
.SYNOPSIS
  驗收測試：用兩個虛構同仁走一遍註冊、核准、專案資料夾、生圖、思考模型，並核對儀表板歸屬是否正確。

.DESCRIPTION
  升級 Open WebUI／LiteLLM 之後、或改了專案外掛之後執行一次。
  * 會真的呼叫 OpenAI，一次約 $0.04（大部分是一張橫式圖；加 -NoImage 約 $0.001）。
  * 測試帳號 acceptance-a@example.com / acceptance-b@example.com 與群組「驗收測試-甲／乙」測完自動刪除。
  * 測完也會刪掉這兩個測試帳號在 LiteLLM 的花費紀錄，儀表板不會留下測試資料（OpenAI 後台仍會算這筆小額花費）。
  * 全部通過顯示 [OK]，任何一項不對顯示 [失敗] 並以結束代碼 1 結束。

.EXAMPLE
  .\scripts\acceptance-test.ps1
  .\scripts\acceptance-test.ps1 -NoImage
#>
param([switch]$NoImage)

. "$PSScriptRoot\_common.ps1"
Set-Location $script:Root
Assert-Docker

$P1 = '驗收測試-甲'; $P2 = '驗收測試-乙'; $Unc = '內部／未分類'
$Script = Join-Path $PSScriptRoot 'acceptance_test.py'
$failures = 0; $dashboardChecked = $false

function Invoke-Phase([string]$Service, [string]$Phase, [string]$WorkDir, [hashtable]$Env = @{}) {
    $envArgs = @('-e', "PHASE=$Phase", '-e', 'PYTHONIOENCODING=utf-8')
    foreach ($k in $Env.Keys) { $envArgs += @('-e', "$k=$($Env[$k])") }
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = & docker compose exec -T @envArgs -w $WorkDir $Service python /tmp/acceptance_test.py 2>$null
    } finally { $ErrorActionPreference = $prev }
    $json = @($out) | Where-Object { "$_".TrimStart().StartsWith('{') } | Select-Object -Last 1
    if (-not $json) { throw "$Service 的 $Phase 階段沒有回傳結果。請看 docker compose logs --tail 100 $Service。" }
    return ($json | ConvertFrom-Json)
}

function Remove-TestSpend {
    # 只刪兩個虛構帳號的花費紀錄（儀表板讀 LiteLLM_SpendLogs）；OpenAI 那邊的實際花費不受影響
    $users = "'acceptance-a@example.com','acceptance-b@example.com'"
    $sql = @"
begin;
delete from "LiteLLM_SpendLogs" where end_user in ($users);
delete from "LiteLLM_DailyEndUserSpend" where end_user_id in ($users);
delete from "LiteLLM_EndUserTable" where user_id in ($users);
commit;
select count(*) from "LiteLLM_SpendLogs" where end_user in ($users);
"@
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = $sql | & docker compose exec -T postgres psql -U postgres -d litellm -q -t -A -v ON_ERROR_STOP=1 2>$null
    } finally { $ErrorActionPreference = $prev }
    if ($LASTEXITCODE -ne 0 -or "$(@($out) | Select-Object -Last 1)".Trim() -ne '0') { throw '刪除測試花費紀錄失敗' }
}

function Test-Check([string]$Name, [bool]$Pass, [string]$Detail = '') {
    if ($Pass) { Write-Ok $Name } else { Write-Fail "$Name $Detail"; $script:failures++ }
}

Write-Step '準備'
$cost = '約 $0.04'; if ($NoImage) { $cost = '約 $0.001' }
Write-Host "    這個測試會真的呼叫 OpenAI（$cost），用虛構帳號，測完自動刪除。"
foreach ($svc in 'open-webui', 'dashboard') {
    # docker compose cp 會把進度印到錯誤輸出，PowerShell 5.1 會誤當成失敗，所以暫時放寬
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & docker compose cp $Script "${svc}:/tmp/acceptance_test.py" 2>$null | Out-Null } finally { $ErrorActionPreference = $prev }
    if ($LASTEXITCODE -ne 0) { throw "複製測試程式到 $svc 失敗。請確認 docker compose ps 裡 $svc 正在執行。" }
}
$since = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - 2

try {
    Write-Step '1. 註冊與核准'
    $s = Invoke-Phase 'open-webui' 'setup' '/app/backend'
    if ($s.error) { throw $s.error }
    Test-Check '新註冊的同仁是「待核准」' ($s.role_A -eq 'pending' -and $s.role_B -eq 'pending') "（實際：$($s.role_A) / $($s.role_B)）"
    Test-Check '待核准時不能聊天' ($s.pending_chat_status -in 401, 403) "（HTTP $($s.pending_chat_status)）"

    Write-Step '2. 同仁操作（對話、專案資料夾、生圖、思考模型）'
    $withImage = '1'; if ($NoImage) { $withImage = '0' }
    $c = Invoke-Phase 'open-webui' 'chat' '/app/backend' @{ WITH_IMAGE = $withImage }
    $fa = @($c.folders_a); $fb = @($c.folders_b)
    Test-Check '專案資料夾自動出現（甲同時在兩個專案）' ($fa.Count -eq 2 -and $fa -contains $P1 -and $fa -contains $P2) "（實際：$($fa -join '、')）"
    Test-Check '專案資料夾自動出現（乙只在一個專案）' ($fb.Count -eq 1 -and $fb -contains $P1) "（實際：$($fb -join '、')）"
    foreach ($k in 'b_outside_forged', 'a_outside', 'a_folder_p2', 'a_subfolder_p1', 'a_think_p2') {
        Test-Check "對話成功：$k" ($c.$k -eq 200) "（$($c.$k)）"
    }
    if (-not $NoImage) { Test-Check '生圖成功（橫式）' ($c.a_image -eq 200) "（$($c.a_image)）" }
    Test-Check '手動選了自己不在的專案：不擋下' ($c.b_manual_nonmember -eq 200) "（HTTP $($c.b_manual_nonmember)）"

    Write-Step '3. 核對儀表板的歸屬'
    Start-Sleep -Seconds 10  # LiteLLM 寫入花費紀錄需要幾秒
    $d = Invoke-Phase 'dashboard' 'dashboard' '/srv' @{ SINCE = "$since" }
    $rows = @($d.rows); $dashboardChecked = $true
    $expected = @(
        @{ p = 'B'; m = 'gpt-6-luna'; j = $P1; why = '乙不在資料夾、只屬於一個專案、冒用的標籤被覆寫' },
        @{ p = 'A'; m = 'gpt-6-luna'; j = $Unc; why = '甲不在資料夾、屬於兩個專案' },
        @{ p = 'A'; m = 'gpt-6-luna'; j = $P2; why = '甲在「乙」資料夾' },
        @{ p = 'A'; m = 'gpt-6-luna'; j = $P1; why = '甲在「甲」的子資料夾' }
    )
    if (-not $NoImage) { $expected += @{ p = 'A'; m = '橫式*'; j = $P1; why = '圖片依時間歸到前一筆的專案' } }
    $expected += @{ p = 'A'; m = 'gpt-6.1-terra'; j = $P2; why = 'GPT-6.1 Terra 中 記在底層模型 gpt-6.1-terra' }
    $expected += @{ p = 'B'; m = 'gpt-6-luna'; j = $P1; why = '乙手動選了不在的專案，改用自動（唯一參與的專案）' }

    Test-Check "儀表板筆數 = $($expected.Count)" ($rows.Count -eq $expected.Count) "（實際 $($rows.Count) 筆）"
    for ($i = 0; $i -lt [Math]::Min($rows.Count, $expected.Count); $i++) {
        $e = $expected[$i]; $r = $rows[$i]
        $ok = ($r.person -eq $e.p -and $r.model -like $e.m -and $r.project -eq $e.j -and [double]$r.spend -gt 0)
        Test-Check ("{0}：記到「{1}」" -f $e.why, $e.j) $ok ("（實際：{0} {1} → {2}，`${3}）" -f $r.person, $r.model, $r.project, $r.spend)
    }
    $total = ($rows | Measure-Object -Property spend -Sum).Sum
    Write-Host ("    這次測試花費：`${0:0.0000}" -f $total)
}
catch {
    Write-Fail $_.Exception.Message
    $failures++
}
finally {
    Write-Step '4. 清除測試資料'
    try {
        $r = Invoke-Phase 'open-webui' 'cleanup' '/app/backend'
        Write-Ok "已刪除測試帳號 $($r.removed_users) 個，以及它們的對話、資料夾、圖片與測試群組"
    } catch { Write-Fail "清除失敗：$($_.Exception.Message)（可以再執行一次本腳本，開頭會先清掉）"; $failures++ }
    try {
        if (-not $dashboardChecked) { Start-Sleep -Seconds 15 }  # 中途失敗時，等 LiteLLM 把還沒寫入的花費紀錄寫完再刪
        Remove-TestSpend
        Write-Ok '已刪除測試帳號的花費紀錄（儀表板不會留下測試資料）'
    } catch { Write-Fail "$($_.Exception.Message)（可以再執行一次本腳本，最後會再刪一次）"; $failures++ }
    foreach ($svc in 'open-webui', 'dashboard') {
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { & docker compose exec -T $svc rm -f /tmp/acceptance_test.py 2>$null | Out-Null } finally { $ErrorActionPreference = $prev }
    }
}

Write-Host ''
if ($failures -eq 0) {
    Write-Host '驗收測試全部通過。' -ForegroundColor Green
    exit 0
} else {
    Write-Host "驗收測試有 $failures 項沒通過，請把上面的畫面截圖給維護人員。" -ForegroundColor Red
    exit 1
}
