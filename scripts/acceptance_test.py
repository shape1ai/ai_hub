"""
驗收測試的容器內部分。不要直接執行，請用 scripts\\acceptance-test.ps1。

用兩個虛構同仁（acceptance-a@example.com、acceptance-b@example.com）與兩個虛構專案
（驗收測試-甲、驗收測試-乙）走一遍同仁會做的事，測完全部刪除（花費紀錄會留下，金額約 $0.03）。

PHASE（環境變數）：
  setup     在 open-webui 容器：註冊兩人（應為待核准）→ 核准 → 建立專案群組並加入成員
  chat      在 open-webui 容器：專案外／專案資料夾／子資料夾對話、生圖、思考模型、冒用標籤、手動選非成員專案
  dashboard 在 dashboard 容器：用儀表板自己的統計邏輯，列出測試同仁從 SINCE 起的每筆花費歸屬
  cleanup   在 open-webui 容器：刪除測試帳號、對話、資料夾、圖片檔、群組
每個階段最後印一行 JSON 給 PowerShell 判讀。
"""

import json
import os
import secrets
import sys
import time
import uuid

sys.path.insert(0, os.getcwd())

PHASE = os.environ.get("PHASE", "")
BASE = "http://localhost:8080"
STATE = "/tmp/aihub_acceptance_state.json"
EMAILS = {"A": "acceptance-a@example.com", "B": "acceptance-b@example.com"}
NAMES = {"A": "驗收甲", "B": "驗收乙"}
P1, P2 = "驗收測試-甲", "驗收測試-乙"
GROUP_NOTE = "acceptance-test.ps1 建立，測完自動刪除"
AUTO = "自動（依專案資料夾）"


def out(obj):
    print(json.dumps(obj, ensure_ascii=False))


def db(sql, **params):
    from sqlalchemy import text
    from open_webui.internal.db import SessionLocal

    s = SessionLocal()
    try:
        r = s.execute(text(sql), params)
        s.commit()
        return r.fetchall() if r.returns_rows else None
    finally:
        s.close()


def cleanup():
    removed = 0
    for email in EMAILS.values():
        for (uid,) in db('select id from "user" where email=:e', e=email):
            for (path,) in db("select path from file where user_id=:u", u=uid):
                if path and path.startswith("/app/backend/data/uploads/") and os.path.isfile(path):
                    os.remove(path)
            for t in ("chat_message", "chat", "folder", "file", "group_member"):
                db("delete from %s where user_id=:u" % t, u=uid)
            db("delete from auth where id=:u", u=uid)
            db('delete from "user" where id=:u', u=uid)
            removed += 1
    for (gid,) in db('select id from "group" where name in (:a,:b) and description=:d', a=P1, b=P2, d=GROUP_NOTE):
        db("delete from group_member where group_id=:g", g=gid)
        db('delete from "group" where id=:g', g=gid)
    if os.path.exists(STATE):
        os.remove(STATE)
    return removed


if PHASE == "cleanup":
    out({"removed_users": cleanup()})

elif PHASE == "setup":
    import requests

    cleanup()  # 上次中斷留下的測試資料
    clash = db('select count(*) from "group" where name in (:a,:b)', a=P1, b=P2)[0][0]
    if clash:
        out({"error": "已經有名為「%s」或「%s」的真實群組，請先改名再測。" % (P1, P2)})
        sys.exit(0)
    st, result = {}, {}
    for who, email in EMAILS.items():
        r = requests.post(BASE + "/api/v1/auths/signup",
                          json={"email": email, "password": secrets.token_hex(8) + "a1", "name": NAMES[who]})
        if not r.ok:
            out({"error": "註冊失敗 HTTP %s：%s" % (r.status_code, r.text[:200])})
            sys.exit(0)
        st[who] = {"id": r.json()["id"], "token": r.json()["token"]}
        result["role_" + who] = r.json().get("role")
    r = requests.post(BASE + "/api/chat/completions", headers={"Authorization": "Bearer " + st["A"]["token"]},
                      json={"model": "gpt-6-luna", "stream": False, "messages": [{"role": "user", "content": "hi"}]})
    result["pending_chat_status"] = r.status_code
    db("update \"user\" set role='user' where id in (:a,:b)", a=st["A"]["id"], b=st["B"]["id"])
    admin = db("select id from \"user\" where role='admin' order by created_at limit 1")[0][0]
    now, groups = int(time.time()), {}
    for name in (P1, P2):
        groups[name] = str(uuid.uuid4())
        db('insert into "group"(id,user_id,name,description,permissions,created_at,updated_at) '
           "values(:id,:u,:n,:d,'{}',:t,:t)", id=groups[name], u=admin, n=name, d=GROUP_NOTE, t=now)
    for who, name in (("A", P1), ("A", P2), ("B", P1)):
        db("insert into group_member(id,group_id,user_id,created_at,updated_at) values(:id,:g,:u,:t,:t)",
           id=str(uuid.uuid4()), g=groups[name], u=st[who]["id"], t=now)
    json.dump(st, open(STATE, "w"))
    out(result)

elif PHASE == "chat":
    import requests

    st = json.load(open(STATE))
    Q = "請只用一句話回答：一加一等於多少？"
    image = os.environ.get("WITH_IMAGE", "1") == "1"

    def hdr(who):
        return {"Authorization": "Bearer " + st[who]["token"]}

    def chat(who, prompt=Q, model="gpt-6-luna", folder_id=None, extra=None):
        r = requests.post(BASE + "/api/v1/chats/new", headers=hdr(who), json={
            "chat": {"title": "驗收測試", "models": [model], "messages": []}, "folder_id": folder_id})
        r.raise_for_status()
        body = {"model": model, "stream": False, "chat_id": r.json()["id"], "id": str(uuid.uuid4()),
                "messages": [{"role": "user", "content": prompt}]}
        body.update(extra or {})
        r = requests.post(BASE + "/api/chat/completions", headers=hdr(who), json=body, timeout=180)
        return r.status_code, r.text[:300]

    def root_folders(who):
        r = requests.get(BASE + "/api/v1/folders/", headers=hdr(who))
        r.raise_for_status()
        return {f["name"]: f["id"] for f in r.json() if not f.get("parent_id")}

    res = {}
    # 1. B 只在一個專案、不在資料夾，還自己塞了別的專案標籤（應被覆寫）
    res["b_outside_forged"] = chat("B", extra={"tags": ["project:" + P2]})[0]
    # 2. A 在兩個專案、不在資料夾
    res["a_outside"] = chat("A")[0]
    # 專案資料夾應在一分鐘內自動出現
    fa = {}
    for _ in range(18):
        fa = root_folders("A")
        if P1 in fa and P2 in fa and P1 in root_folders("B"):
            break
        time.sleep(5)
    res["folders_a"] = sorted(n for n in fa if n in (P1, P2))
    res["folders_b"] = sorted(n for n in root_folders("B") if n in (P1, P2))
    if P1 in fa and P2 in fa:
        # 3. A 在「乙」資料夾
        res["a_folder_p2"] = chat("A", folder_id=fa[P2])[0]
        # 4. A 在「甲」底下的子資料夾
        r = requests.post(BASE + "/api/v1/folders/", headers=hdr("A"), json={"name": "子資料夾", "parent_id": fa[P1]})
        res["a_subfolder_p1"] = chat("A", folder_id=r.json().get("id"))[0] if r.ok else "subfolder HTTP %s" % r.status_code
        # 5. 緊接著生一張橫式圖（最便宜的格式；沒有對話編號，儀表板要靠時間歸到「甲」）
        if image:
            # 名稱含價格、可能會改，所以用連線 ID「landscape」找
            models = requests.get(BASE + "/api/v1/images/models", headers=hdr("A")).json()
            ref = next((m["id"] for m in models if m.get("connection_id") == "landscape"), None)
            r = requests.post(BASE + "/api/v1/images/generations", headers=hdr("A"),
                              json={"model": ref, "prompt": "簡單的藍色圓形圖示，白色背景"}, timeout=300)
            res["a_image"] = r.status_code if ref else "找不到連線 landscape"
        # 6. A 在「乙」資料夾用 Terra｜思考
        res["a_think_p2"] = chat("A", prompt="請想一想，再用一句話回答：三的平方是多少？",
                                 model="gpt-6.1-terra-think", folder_id=fa[P2])[0]
    # 7. B 手動選了自己不在的專案 → 應被拒絕
    vurl = BASE + "/api/v1/functions/id/project_selector/valves/user/update"
    requests.post(vurl, headers=hdr("B"), json={"current_project": P2})
    code, text_ = chat("B")
    res["b_manual_nonmember"] = code
    res["b_manual_nonmember_refused"] = code != 200 and "你不在專案" in text_
    requests.post(vurl, headers=hdr("B"), json={"current_project": AUTO})
    out(res)

elif PHASE == "dashboard":
    from datetime import datetime, timezone

    from app.data import fetch_rows, today_local

    since = datetime.fromtimestamp(float(os.environ["SINCE"]), timezone.utc)
    d = today_local()
    rows = [
        {"person": "A" if r.person == EMAILS["A"] else "B", "model": r.model, "project": r.project,
         "spend": r.spend}
        for r in fetch_rows(d, d)
        if r.person in EMAILS.values() and r.when >= since
    ]
    out({"rows": rows})
