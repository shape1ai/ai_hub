<#
.SYNOPSIS
  安裝或更新 AI Hub 的「技能」與「提示詞範本」，並開放給所有同仁使用。也可以用 -Remove 移除。
    技能「廣告視覺設計」：openwebui\skills\ad-visual-design\SKILL.md（同仁要生廣告圖時，模型會自己讀）
    提示詞範本「/廣告圖」：openwebui\prompts\ad-image.md（同仁在輸入框打 /廣告圖，填表後送出）

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\install-content.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\install-content.ps1 -Remove

.NOTES
  改了 SKILL.md 或 ad-image.md 後再執行一次本腳本即可更新，不用重啟。
  做的事和管理者在「工作區 → 技能／提示詞」新增一樣，另外開放給所有同仁（只能用，不能改）。
#>
param([switch]$Remove)
. "$PSScriptRoot\_common.ps1"

$SkillSource = Join-Path $Root 'openwebui\skills\ad-visual-design\SKILL.md'
$PromptSource = Join-Path $Root 'openwebui\prompts\ad-image.md'
foreach ($f in @($SkillSource, $PromptSource)) { if (-not (Test-Path $f)) { throw "找不到檔案：$f" } }

$py = @'
import asyncio, json, os, re, logging
logging.disable(logging.CRITICAL)
from sqlalchemy import text
from open_webui.internal.db import SessionLocal
from open_webui.models.skills import Skills, SkillForm
from open_webui.models.prompts import Prompts, PromptForm
from open_webui.models.access_grants import AccessGrants

SKILL_ID = "ad-visual-design"
PROMPT_COMMAND = "\u5ee3\u544a\u5716"          # /ad-image (Chinese command)
PROMPT_NAME = "\u5ee3\u544a\u5716\uff08\u586b\u8868\u751f\u6210\uff09"
GRANTS = [{"principal_type": "user", "principal_id": "*", "permission": "read"}]
action = os.environ["AIHUB_ACTION"]

s = SessionLocal()
admin = s.execute(text('SELECT id FROM "user" WHERE role = \'admin\' ORDER BY created_at LIMIT 1')).scalar()
s.close()


def front(content):
    m = re.match(r"\A---\s*\n(.*?)\n---\s*\n", content, re.S)
    meta = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
    return meta


async def main():
    out = {"ok": True, "action": action}
    if action == "remove":
        if await Skills.get_skill_by_id(SKILL_ID):
            await AccessGrants.revoke_all_access("skill", SKILL_ID)
            out["skill"] = bool(await Skills.delete_skill_by_id(SKILL_ID))
        if await Prompts.get_prompt_by_command(PROMPT_COMMAND):
            out["prompt"] = bool(await Prompts.delete_prompt_by_command(PROMPT_COMMAND))
        print(json.dumps(out)); return

    content = open("/tmp/aihub_skill.md", encoding="utf-8").read()
    meta = front(content)
    name, desc = meta.get("name") or SKILL_ID, meta.get("description") or ""
    if await Skills.get_skill_by_id(SKILL_ID):
        await Skills.update_skill_by_id(SKILL_ID, {"name": name, "description": desc, "content": content,
                                                   "is_active": True}, user_id=admin)
        out["skill"] = "updated"
    else:
        await Skills.insert_new_skill(admin, SkillForm(id=SKILL_ID, name=name, description=desc,
                                                       content=content, is_active=True))
        out["skill"] = "created"
    await AccessGrants.set_access_grants("skill", SKILL_ID, GRANTS)
    sk = await Skills.get_skill_by_id(SKILL_ID)
    out["ok"] = bool(sk and sk.is_active)

    body = open("/tmp/aihub_prompt.md", encoding="utf-8").read()
    form = PromptForm(command=PROMPT_COMMAND, name=PROMPT_NAME, content=body, access_grants=GRANTS)
    if await Prompts.get_prompt_by_command(PROMPT_COMMAND):
        await Prompts.update_prompt_by_command(PROMPT_COMMAND, form, admin)
        out["prompt"] = "updated"
    else:
        await Prompts.insert_new_prompt(admin, form)
        out["prompt"] = "created"
    p = await Prompts.get_prompt_by_command(PROMPT_COMMAND)
    if p:
        await AccessGrants.set_access_grants("prompt", p.id, GRANTS)
    out["ok"] = out["ok"] and bool(p)
    print(json.dumps(out))

asyncio.run(main())
'@

Push-Location $Root
try {
    Assert-Docker
    $action = 'install'
    if ($Remove) { $action = 'remove' }
    if (-not $Remove) {
        Write-Step '複製技能與提示詞範本到 Open WebUI'
        Invoke-Native 'docker compose cp（技能）' { docker compose cp $SkillSource 'open-webui:/tmp/aihub_skill.md' }
        Invoke-Native 'docker compose cp（範本）' { docker compose cp $PromptSource 'open-webui:/tmp/aihub_prompt.md' }
    }
    Write-Step $(if ($Remove) { '移除技能與提示詞範本' } else { '安裝／更新技能與提示詞範本，開放給所有同仁' })
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = $py | docker compose exec -T -w /app/backend -e "AIHUB_ACTION=$action" open-webui python - 2>&1
    } finally { $ErrorActionPreference = $prev }
    $json = @($out) | Where-Object { "$_".TrimStart().StartsWith('{') } | Select-Object -Last 1
    if (-not $json) {
        Write-Fail '沒有收到結果。下面是 Open WebUI 的輸出：'
        @($out) | Select-Object -Last 15 | ForEach-Object { Write-Host "    $_" }
        exit 1
    }
    $r = $json | ConvertFrom-Json
    if (-not $r.ok) { Write-Fail "失敗：$json"; exit 1 }
    if ($Remove) {
        Write-Ok '已移除技能「廣告視覺設計」與提示詞範本「/廣告圖」'
    } else {
        Write-Ok "技能「廣告視覺設計」：$(if ($r.skill -eq 'created') { '已安裝' } else { '已更新' })"
        Write-Ok "提示詞範本「/廣告圖」：$(if ($r.prompt -eq 'created') { '已安裝' } else { '已更新' })"
        Write-Host '    同仁重新整理頁面後生效。' -ForegroundColor Gray
    }
} finally {
    if (-not $Remove) {
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { docker compose exec -T open-webui rm -f /tmp/aihub_skill.md /tmp/aihub_prompt.md *> $null } finally { $ErrorActionPreference = $prev }
    }
    Pop-Location
}
