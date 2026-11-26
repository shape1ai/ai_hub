# AI Hub：公司共用 AI 平台（Open WebUI + LiteLLM）

同仁用瀏覽器使用 GPT 與 Gemini，按用量付費；花費自動依「人」與「專案」分類；老闆在中文儀表板看用量。

- 架設計畫：[`AI 共用平台架設計畫（Open WebUI + LiteLLM）.md`](./AI%20共用平台架設計畫（Open%20WebUI%20+%20LiteLLM）.md)
- 管理者：[`維運手冊.md`](./維運手冊.md)
- 同仁：[`同仁使用說明.md`](./同仁使用說明.md)
- AI 助手：[`AGENTS.md`](./AGENTS.md)

## 在主機上第一次架設

前提：已完成架設計畫的「開工前準備」與「階段 1」（Docker Desktop 已安裝並在執行）。

1. 把這個 repo 下載到 `C:\ai-hub`（**不要**放在 OneDrive 或桌面，`.env` 會被同步上雲）：
   ```powershell
   git clone https://github.com/shape1ai/ai_hub.git C:\ai-hub
   ```
2. 產生 `.env` 與內部密碼：
   ```powershell
   cd C:\ai-hub
   .\scripts\init-env.ps1
   ```
3. 用記事本打開 `C:\ai-hub\.env`，**親手**貼上 `OPENAI_API_KEY` 與 `GEMINI_API_KEY`，存檔。
4. 確認 `litellm\config.yaml` 裡要開放的模型（階段 2 由管理者決定）。
5. 啟動：
   ```powershell
   .\scripts\setup.ps1
   ```
6. 依 `維運手冊.md` 的「第一次啟動後」完成 Open WebUI 管理者註冊、安裝專案選單、建立儀表板帳號。

若 PowerShell 說「已停用指令碼執行」，先在同一個視窗執行：
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

## 目前狀態

2026-11-26：已在主機上架設完成並通過驗收測試（`.\scripts\acceptance-test.ps1`），公司網路內的網址是 `http://192.168.0.53:3000`（儀表板 `:3001`）。升級或改外掛後請再跑一次驗收測試。
