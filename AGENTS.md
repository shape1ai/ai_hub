# AGENTS.md：給接手維護的 AI 助手

> 本檔與 `CLAUDE.md` 內容相同；改一份就要同步另一份。
> 給人看的說明在 `維運手冊.md`（老闆、管理者、IT；依問題查）與 `同仁使用說明.md`（同仁，截圖在 `docs/img/`）。

## 這是什麼

公司內部共用的 AI 平台，全部用 Docker 跑在一台 Windows 11 主機上（Docker Desktop + WSL2）：

| 服務 | 用途 | 對外 |
| --- | --- | --- |
| `open-webui` | 同仁用的聊天網頁 | 區域網路 `:3000`（Windows 防火牆只開給公司網段） |
| `litellm` | 記帳閘道器，唯一保存 OpenAI / Gemini 金鑰的地方 | **只有** `127.0.0.1:4000` |
| `postgres` | 兩個資料庫：`litellm`、`openwebui`；外加唯讀帳號 `dashboard_ro` | 無（`db` 內部網路） |
| `dashboard` | 自製中文花費儀表板（FastAPI + Jinja，無外部圖表套件） | 區域網路 `:3001` |

設定都在 `docker-compose.yml`、`litellm/config.yaml`、`.env`（不進 git）。
`:3000`、`:3001` 綁定的位址由 `.env` 的 `LAN_BIND` 決定：`127.0.0.1`（預設，只有主機）或 `0.0.0.0`（開放給公司網路，階段 6 才改）。

## 記帳怎麼運作

- **人**：Open WebUI 設 `ENABLE_FORWARD_USER_INFO_HEADERS=true`，後端自動送 `X-OpenWebUI-User-Email`；LiteLLM 用 `general_settings.user_header_mappings`（備援 `user_header_name`）把它當成 end user（customer）。同仁無法偽造，因為 LiteLLM 只接受主機內部連線。
- **專案**：`openwebui/functions/project_selector.py`（Open WebUI 全域 Filter，2.4）。inlet 把 `body["tags"]` 覆寫成 `["project:<專案名>"]`（Open WebUI 0.13 會原樣轉給 LiteLLM，已實測），LiteLLM 存進 `LiteLLM_SpendLogs.request_tags`，並用 status 事件在回覆上方顯示「記帳專案」。
  - 判斷順序：對話所在資料夾（含上層）名稱＝同仁所屬專案 → UserValve 手動選擇（選的專案已結案或已不是成員：不擋下，當成「自動」繼續判斷，status 加註說明；2.2.0 起）→ 只屬於一個專案 → `內部／未分類`。
  - 專案＝Open WebUI 群組；`[結案]` 開頭＝結案；`[非專案]` 開頭＝不是專案。外掛與 `dashboard/app/data.py` 用同一套規則，改要一起改。
  - 外掛在背景每 60 秒替每位專案成員建立同名根資料夾；只新增，不刪、不改名。背景工作在模組載入時啟動（inlet 也會補啟動），存在 `sys._aihub_project_folder_sync_task`，模組重新載入時先取消舊的，避免兩份同時跑建出重複資料夾。Open WebUI 重啟後要等第一則訊息載入外掛才開始。
  - 專案知識庫（2.3.0，2026-12-11）：名稱是「專案名｜專案知識庫」的知識庫，背景同步時掛到成員的同名根資料夾（`folder.data.files` 加 `{type: collection, id, name}`，`folder.meta.aihub_project_kb` 記下已掛的 id，之後同仁拿掉就不再掛回去）。非成員的同名資料夾不掛。inlet 在判斷出專案且該專案有知識庫、而且不是背景工作（`metadata.task`）時，在 system 訊息加一句「需要客戶偏好等資訊時先用知識庫搜尋工具查；標待確認的不當定案；一般問題不查」。0.13 走 native 函式呼叫：資料夾知識庫不會直接塞進提示，而是 `metadata.folder_knowledge` → `get_attached_knowledge` 給模型 `query_knowledge_files` 等工具（只限掛上的知識庫）；沒掛時模型拿到的是 `query_knowledge_bases`（可查同仁有權限的所有知識庫）。已在容器內直接呼叫 inlet 驗證四種情況；尚未用真模型端到端測試。2.4.0：知識庫查詢只認擁有者是 admin 的（`JOIN "user" ... role = 'admin'`，因為試辦群組現在能自己建知識庫）；提示加上「新舊衝突以日期新的為準」與「使用者要求時才用 add_to_project_knowledge 寫入」。
  - Open WebUI 0.13 的 Groups API 是 async，下拉選單選項函式必須同步，所以群組查詢用 `open_webui.internal.db.SessionLocal` 直接查 `"group"` + `group_member`。升級 Open WebUI 後先確認這兩個表與 `Folders`/`Chats.get_chat_folder_id` 還在。
  - 外掛的安裝版本在 Open WebUI 資料庫裡；改了 repo 的檔案要再貼到管理者面板 → 函式（ID `project_selector`）。
- **背景請求**（自動標題等）沒有專案標籤：LiteLLM 用 `extra_spend_tag_headers: [x-openwebui-chat-id]` 記下對話編號，儀表板用同一對話的專案補上。
- **圖片／影片**：GPT-6 在對話中用原生工具 `generate_image` 生圖時，圖片請求**沒有**對話編號也沒有專案標籤（只有人）。儀表板用「同一人前後 `MEDIA_MATCH_SECONDS`（120 秒）內最近的有專案標籤請求」補上專案（`dashboard/app/data.py`）。
- **儀表板顯示（2026-12-16，映像 `ai-hub-dashboard:1.6.3`）**：1.6.3（管理者要求）：依人的「N 次」是按鈕（`button.count-pop`），點了在滑鼠旁彈出 `.count-popover`（`static/filters.js`：移到 body、固定定位、超出視窗時改放左／上；點外面、Esc、捲動、縮放視窗關閉），內容是 `summarize()` 每人的 `models`（`model_label()`：`gpt-6.2-sol`→「GPT-6.2 Sol」、embedding→「知識庫索引」、`gpt-image-edit`→「圖片：改圖」、生圖預設→「圖片：自動」等；次數多→少、佔他的次數 %）。花費紀錄只有底層模型，分不出輕度／中／高。1.6.2：依專案／依人列內長條 12px、圓環 42px；右欄 `.rk-side` 跨兩列，「細部」`.rk-more` 緊接在圖例下（展開時改整列寬、第 3 列）。1.6.1（管理者要求）：依專案、依人的次數放在金額左邊（`.rk-count`），右欄不再顯示累計；兩邊的明細收合標題都叫「細部」；顏色**刻意不統一**：依專案與頂端用 `--p`（藍色第一），依人卡片 `.by-person` 用 `--q`（1.6.2 管理者指定：陶土色 `#c96442`／暗 `#b5573a` 開頭，配深藍、深綠、土黃、梅紫、湖藍、灰紫、橄欖綠的低彩度組；用 OKLCH 挑色讓彩度剛好過驗證器 0.1 下限，真正的莫蘭迪灰色會被判「讀起來像灰色」不及格；亮暗都通過）。1.6.0：依專案、依人每列改成兩欄（`.rk-row`：左＝名稱＋分段長條＋圖例，右＝金額＋小圓環 `ring` 巨集＋次數），圓環＝佔所選期間花費 %（墨色 `--ink-2`，不用類別色；只看一個專案時依專案不顯示圓環）；依人的長條改成各專案分段（`_project_segments`，每人的明細表同色塊），每人提醒量表拿掉、只留超過時的「本月超過提醒」標示；（1.6.0 曾把全頁改成橘色第一，1.6.1 已改回，見上）。已刪除的專案（`project_status`＝已刪除）不列在依專案與專案選單，頂端進度條／各人長條併成灰色 `DELETED_LABEL`「已刪除的專案」；讀不到群組時不藏（`_deleted_checker`）。「進行中」標籤拿掉，只標「結案」。`summarize(hidden_people=…)`：設定頁「不列在『依人』的帳號」（`store.get_hidden_people()`，settings 表 `hidden_people`，預設 `HIDDEN_PEOPLE_DEFAULT`；目前設定了 4 個系統／示範／測試帳號）不列在依人與專案的同仁明細，花費仍算進合計。以下為 1.5.0 的說明：版面（管理者要求）：頭條卡（含上月同期、上月全月一行）→ 所選期間合計一行 → 依專案／依人 → 頁尾三個 `<details class="card fold">` 收合區（「未分類」佔比、依模型、文字／圖片／影片，標題列顯示重點數字）；每日花費圖與 `charts.js` 已拿掉，上月全月、佔公司每月預算小卡併進頭條卡。頭條卡改成全寬，含「佔公司每月上限」與預算進度條（`month_overview()` 的 `segments`／`_project_segments`：全長＝設定頁的公司每月預算（目前 $105），已用部分依本月專案花費分段、同一組 `--p1`～`--p8` 顏色＋「其他 N 個專案」；超過上限時全長改成本月花費、外框紅色），原本的「佔公司每月預算」小卡拿掉。依人、依模型的排行長條＝佔所選期間（或所選專案）花費的比例（`share`，旁邊寫「佔 xx%」；不再是「÷ 第一名」）。依專案的長條是 100% 分段長條（`_person_segments`）：每位同仁一段，依該專案該期間花費由大到小給顏色 `--p1`～`--p8`（dataviz 預設 8 色固定順序；2026-12-10 用驗證器對本頁亮底 `#fcfbf8`、暗底 `#262520` 檢查過，亮色有 4 色低於 3:1，所以每條下方一定要有名字＋% 的圖例），超過 8 人時前 7 人上色、其餘併成灰色「其他 N 人」（不要加第 9 色）。期間按鈕已拿掉「近 30 天」（管理者要求）。查詢參數 `project`（只看一個專案；影響每日、依專案、依人、類別、模型與 CSV 匯出，不影響本月總覽、「未分類」佔比、每人本月提醒）與 `sort`（`spend`／`count`／`name`，見 `data.SORTS`）。依人、依專案都可展開「細部」（依人：各專案、佔他自己 %；依專案：各同仁、佔本專案 %、用過的模型）。期間按鈕顯示日期（`quick_ranges()` 的 `dates`）。換專案／排序自動送出（`static/filters.js`）。
- **推理程度**：Open WebUI 基本模型（Luna、Sol、Astra）的 params 都是 `reasoning_effort: low`；選單名稱用 ChatGPT 官方名稱 + 官方繁中推理等級（low＝輕度、medium＝中、high＝高，例如「GPT-6.2 Sol 中」，2026-12-15 起）；「中／高」選項是 Open WebUI 自訂模型（`gpt-6.2-sol-think` = medium、`gpt-6.2-sol-deep` = high、`gpt-6.3-astra-think` = medium，base_model_id 指向基本模型），不在 LiteLLM 設定裡，花費記在底層模型名下。`add-model.ps1` 新增的模型預設 low（`-Effort`），`-Remove` 會連同以它為底的自訂模型一起刪。
- **網路搜尋（2026-12-07）**：GPT 模型在 `litellm/config.yaml` 用 `openai/responses/<代號>` + `model_info.mode: responses`（寫 `chat` 會讓 LiteLLM 走回 chat completions、搜尋工具失效）+ `litellm_params.tools: [{type: web_search}]` + `search_context_cost_per_query`（$0.01／次）。Open WebUI 預設 native 函式呼叫，每個請求都會帶內建工具（時間、ask_user 等）加 `reasoning_effort`，LiteLLM 本來就會把這種請求轉到 Responses API；部署設定的 `tools` 會和請求的 `tools` 合併（2026-12-07 用本機假 OpenAI 伺服器驗證：合併、圖片輸入、串流、搜尋花費都正常；串流時 LiteLLM 不轉送 `url_citation` annotations，來源靠回答內文的連結）。`add-model.ps1` 新增 OpenAI 模型時自動套用同樣設定。Open WebUI 自己的網路搜尋（`ENABLE_WEB_SEARCH`）保持關閉。Gemini 不開 Google Search grounding：條款要求顯示 Search Suggestions，Open WebUI 顯示不了。
- **Gemini（2026-12-18）**：`gemini-4-hydrogen`／`gemini-4-neon`／`gemini-4-carbon` 用 `add-model.ps1 -Provider gemini -Effort default` 新增並公開（不送 reasoning_effort），顯示名「Gemini 4 Hydrogen」等；LiteLLM 1.108.17 內建價格與 Google 價目表一致，config 也寫了。舊 `gemini-3.5-flash`／`gemini-3.1-pro` 已移除。Gemini 的原生函式呼叫可用（實測 Hydrogen 呼叫 create_word_file、花費帶專案標籤）。影片：Gemini API 的 Veo 2026-10-22 全部停用，替代是 `gemini-omni-1.2-flash`（Interactions API，`client.interactions.create`，response_format 可設 aspect_ratio／resolution／duration 3–15s，約 $0.07／秒 720p）。Open WebUI 0.13.4 的影片功能只打 OpenAI 格式 `/videos`，LiteLLM 1.108.17 對 gemini 轉成 `:predictLongRunning`，Omni 回 NOT_FOUND；LiteLLM 有 interactions 的 google_endpoints 路由，`gemini/gemini-omni-1.2-flash` 的 model_cost 有 `output_cost_per_video_token`，要做影片可從這裡寫 Open WebUI 工具（未做）。
- **Gemini 生圖（2026-12-18）**：LiteLLM `NanoBanana3(Gemini)$0.04-0.05`、`NanoBanana3(2K)$0.06` → `gemini/gemini-nano-banana-3`（2K 版在 litellm_params 加 `imageConfig: {imageSize: 2K}`；這時 OpenAI 的 size 轉出的 aspectRatio 會被蓋掉，所以 Open WebUI 連線 size 不設，比例由提示詞決定，實測直式海報 1752×2336）。Open WebUI `images.connections` 的 `nanobanana`／`nanobanana2k`，生圖＋改圖都勾，名稱英文（改圖標頭）。LiteLLM 內建價格，實測 1K $0.041–0.051、2K $0.058–0.060。Hydrogen＋NanoBanana3 聊天實測：先照 ad-visual-design 技能問問題，再呼叫 generate_image；圖片花費沒有專案標籤（同 GPT 生圖，儀表板用 MEDIA_MATCH_SECONDS 補）。舊 `nano-banana`（gemini-3.1-flash-image）已移除。
- **首頁建議與模型說明（2026-12-16）**：`ui.prompt_suggestions` 用 `Config.upsert` 寫入 6 個公司示範建議（title=[標題, 副標], content）；前端顯示順序是「所選模型的 `meta.suggestion_prompts` ?? 預設建議」。點建議送出與否是個人設定 `settings.ui.insertSuggestionPrompt`（預設 false＝直接送出），已對 27 個帳號設 true，新帳號靠 postgres 觸發器 `aihub_default_ui_settings`（`user` 表 BEFORE INSERT，只在沒有這個鍵時補 true）。升級 Open WebUI 若 `user.settings` 欄位改名，觸發器要跟著改或刪。模型說明＝推理強度＋適合工作（文字以管理者定稿為準，見下一條）；可讀上下文三個模型都是 1,050,000（輸入上限 922,000），上傳檔案走 RAG（top_k 10、chunk 1024，`rag.full_context` false），所以說明不寫上下文。
- **廣告圖技能與範本（2026-12-16）**：Open WebUI 技能 `ad-visual-design`（「廣告視覺設計」，來源 `openwebui/skills/ad-visual-design/SKILL.md`）與提示詞範本 `/廣告圖`（來源 `openwebui/prompts/ad-image.md`，`{{欄位}}` 會跳表單），都用 `scripts/install-content.ps1` 安裝／更新（-Remove 移除），讀取權限 `user:*`。0.13 的技能機制：模型 builtinTools.skills 預設開、function_calling 非 legacy 時，每個模型只收到技能名稱＋說明清單，需要時呼叫 view_skill 讀全文；所以 Luna 生廣告圖也會先補需求。模型說明（2026-12-16 管理者定稿）：Astra 輕度寫明「複雜的廣告圖可以用、一般生圖不需要」，Astra 中結尾「（最貴）」。不要把生圖指南放進系統提示詞（每則對話都會帶）。
- **上傳類型限制（2026-12-17）**：`rag.file.allowed_extensions` 設 46 種可讀格式（Open WebUI 0.13 在 `routers/files.py` upload 時 `process=True` 才檢查，錯誤訊息英文且寫死）；中文說明靠可關閉的橫幅 `ui.banners` id `aihub-upload-types`（關閉記在 localStorage `dismissedBannerIds`）。起因：`.key` 被當文字抽成 750 萬字亂碼、254 次 embedding。清除單一檔案的亂碼：`VECTOR_DB_CLIENT.delete_collection("file-<id>")`＋把 `file.data.content` 換成短句（< `rag.full_context_char_threshold` 50000 時直接用內文，不查向量庫）。
- **圖片處理與程式碼直譯器（2026-12-17）**：工具 `aihub_image_tools`（`openwebui/tools/image_tools.py`）：`trace_image_to_svg(filename, colors 0|2-12, detail low|medium|high, image -1)` 用 `__messages__` 裡 Open WebUI 已轉好的 base64 圖片（`convert_url_images_to_base64` 在 inlet 前執行），OpenCV bilateral → Lab k-means（固定種子）→ 每色 `findContours(RETR_CCOMP)` 外框＋挖空、`approxPolyDP` 後以邊中點做二次貝茲、`fill-rule=evenodd`，背景＝邊框最多的色；長邊縮到 2400 工作，座標乘回原尺寸。`render_foil_mockup(filename, foil_color, strength, paper_texture, image)` 以 HSV（或指定色碼 Lab ΔE<28）找金色，只在遮罩內加斜向反光、distanceTransform 斜面光、固定種子細紋；遮罩外只有可關的紙紋與 1px 陰影（實測遮罩外最大差 32/255）。存檔與 `file_output` 相同（`upload_file_handler(process=False)` → `chat:message:files`，先送 `{type:image}` 預覽）。2026-12-17 Luna 端到端呼叫兩支工具成功。程式碼直譯器 `code_interpreter.enable=true`、engine pyodide（`code_execution.enable` 仍 false），`ENABLE_PYODIDE_FILE_PERSISTENCE` 未設→前端用 `sandbox="allow-scripts"` iframe，Claude 桌面版內建瀏覽器擋住 opaque-origin 的子資源，所以只能在 Edge/Chrome 測。Pyodide 套件靠正規式偵測 import（不含 PIL；`import matplotlib` 會帶入 pillow），映像內 pyodide 沒有 opencv/scikit-image wheel。沙盒的 `/mnt/uploads` 來自 `metadata.files`＝`form_data.files`（inlet 之後 `form_data.pop('files')` 才寫進 metadata，所以過濾器要改 `body["files"]`），前端只用每項的 `id`、`name` 以同仁 token 抓 `/api/v1/files/{id}/content`。圖片不在 `files` 裡，所以全域過濾器 `aihub_sandbox_images`（`openwebui/functions/sandbox_images.py`，`scripts/install-function.ps1` 安裝）在 `features.code_interpreter` 開啟時，從 `Chats` 紀錄與 `metadata.user_message.files` 找該同仁擁有的 image/* 檔（最新 8 張、40 MB），以 `type: "filesystem"` 加入（`chat_completion_files_handler` 會略過這個 type，不做 RAG），並在系統訊息加檔名與 `import matplotlib` 提示。2026-12-17 在內建瀏覽器驗證前端確實抓了這些檔案；同日管理者在 Edge 確認沙盒讀得到圖片（列出檔案、Pillow 讀出尺寸）。
- **產生檔案（2026-12-09）**：Open WebUI 工具 `aihub_file_output`（原始碼 `openwebui/tools/file_output.py`，v1.2：`create_text_file(filename, content, format=md|txt)`、`create_word_file(filename, content=Markdown)`、`create_excel_file(filename, sheets=[{name, rows}])`、`create_svg_file(filename, svg)`）。SVG（2026-12-17）：`sanitize_svg()` 去掉程式碼圍欄、拒絕 DOCTYPE/ENTITY、補 xmlns、lxml `XMLParser(resolve_entities=False, no_network=True, load_dtd=False)`，刪除 script/foreignObject/iframe/object/embed/animate*/set 等元素、所有 on* 屬性、非 `#` 或非 data:image（png/jpeg/gif/webp）的 href、含 javascript: 的屬性、style 與 <style> 裡非 `url(#…)` 的 url() 和 @import；必須有 viewBox 或 width+height，上限 10 萬個元素。`save_file(image_preview=True)` 會在同一則回覆多發一個 `{type: image, url}` 當預覽（`/api/v1/files/{id}/content` 對非 text/plain、非 PDF 一律 `Content-Disposition: attachment`，<img> 顯示 SVG 不執行程式）。2026-12-17 在容器內用 `open_webui.main.app` 建 Request 實際存檔驗證（檔名、image/svg+xml、內容正確，測試檔已刪），另測惡意 SVG 全數清除；尚未在登入的瀏覽器看預覽圖。Word：pandoc 先 `--sandbox -t json` 讀 Markdown，Python 拿掉 Image（換成替代文字）與 RawBlock/RawInline，再 `-f json -t docx --reference-doc`（此版 pandoc 3.1.11 的 `--sandbox` 輸出 docx 會失敗「Could not find data file」，所以靠拿掉圖片／原始區塊確保不讀檔、不連網；已測 `![](/etc/passwd)`、遠端圖片、`{=openxml}` 都不會進檔案）；reference docx 是 pandoc 預設範本把 eastAsia 字型設成微軟正黑體（拿掉 eastAsiaTheme），轉完用 python-docx 補表格框線。Excel：openpyxl，純數字字串轉數字（0 開頭維持文字）、千分位與百分比套格式、`=` 開頭是公式、標題列粗體凍結篩選、依全形寬度算欄寬，上限 20 個工作表／20 萬格。共用 `save_file()`：用 `routers.files.upload_file_handler(process=False)` 存進 Open WebUI 檔案區（擁有者＝同仁），`Chats.insert_chat_files` + `add_message_files_by_id_and_message_id` 寫進該則回覆，再發 `chat:message:files` 事件（`type: file`，附 `file.data.content` 前 20,000 字當預覽），做法同內建 `generate_image`。`scripts/install-tool.ps1` 在容器內用 `Tools.insert_new_tool`/`update_tool_by_id` 安裝、`AccessGrants` 開放 `user:* read`、把 ID 加進每個啟用模型的 `meta.toolIds`（前端依此預設勾選；會保留模型原本的 access grants 與 params），`-Remove` 反向。`add-model.ps1` 新增模型時若工具存在就加進 `toolIds`。2026-12-09 已在容器內直接呼叫工具驗證（中文檔名清理、md/txt/docx/xlsx、拒絕 pptx、空內容、位元組一致、擁有者正確，測試檔已刪）；尚未用真模型端到端測試。文字檔附 `file.data.content` 預覽；docx／xlsx 不附，Open WebUI 的檔案視窗會自己抓檔案預覽。PPT 可用容器內的 python-pptx 擴充；PDF 缺中文字型與產生器。
- **向量模型與專案知識庫（2026-12-10）**：Open WebUI 嵌入引擎改為 `openai`（`http://litellm:4000/v1`、金鑰同聊天連線、`text-embedding-3-small`、批次 32），用管理 API `POST /api/v1/retrieval/embedding/update` 設定（容器內以 `create_token({id, session_stamp, typ:"session"})` 產生短效管理者 token；0.13 的 token 必須帶 `session_stamp`）。LiteLLM 加 `mode: embedding` 的 `text-embedding-3-small`（$0.02／百萬 tokens）；Open WebUI 有同名模型列，設 `is_active=false`。換之前 chroma 沒有任何 collection，所以不用重建索引；之後若換向量模型要重新索引（維度不同：MiniLM 384、3-small 1536）。虛構資料測試：三檔三問 top-1 全對，測試知識庫與向量已刪（注意：刪檔案不會刪 `file-<id>` collection，要用 chromadb 手動刪）。試辦知識庫 `格上｜專案知識庫`（access grant：group 格上 read，同仁沒有 workspace.knowledge 權限，由管理者上傳）；已驗證 9 位成員可讀、15 位非成員不可讀。2026-12-11 另開 `中華汽車｜專案知識庫`、`金酒｜專案知識庫`（同樣只給同名群組 read），三個知識庫各放一份交接文件（容器內用 API：`/knowledge/create` → `AccessGrants.set_access_grants` → `/files/` → `/knowledge/{id}/file/add`）；以 top_k 10 測試，答案段落都排第 1。注意：模型走 native 函式呼叫，知識庫不會自動塞進提示，而是給模型知識庫工具；沒用 # 也沒掛在資料夾時，模型只有在自己判斷需要時才會去查。嵌入請求的 end_user 由 `ENABLE_FORWARD_USER_INFO_HEADERS` 帶上，沒有專案標籤。
- **專案成員加知識（2026-12-11）**：兩條路。(1) 工具 `aihub_project_knowledge`（`openwebui/tools/project_knowledge.py`，`install-tool.ps1 -Tool project_knowledge`，已掛到所有啟用模型的 `toolIds`；`add-model.ps1` 也會掛）：`add_to_project_knowledge(title, content, status=已定案|待確認)`。從 `__metadata__.folder_id` 或 chat 的 folder 往上找，第一個名稱等於使用者所屬進行中專案群組的資料夾（資料夾擁有者必須是本人）→ 找擁有者是 admin 的 `專案名｜專案知識庫` → `upload_file_handler(process=False, user=同仁)` 存成 Markdown（擁有者＝同仁）→ `process_file(file_id)`（同仁身分，`async with get_async_db()` 傳 db；傳 None 會 `'NoneType' has no attribute 'commit'`）→ `Knowledges.add_file_to_knowledge_by_id` → `process_file(collection_name=kid)` 用 admin 身分（所以不需要 KB write 權限）。失敗就移除連結並刪檔。只新增，不提供改／刪。容器內以真成員（金酒）直接呼叫驗證：成功寫入（檔案連結、`file-<id>` 與 KB collection 各 1 chunk）、不在資料夾／非成員／內容太短都拒絕；測試檔已刪。注意：Open WebUI 用內建 Chroma（`VECTOR_DB` 空），**從另一個 python 行程寫入向量，執行中的伺服器看不到**（多行程不安全），所以這種測試的檢索結果不準，測完要用 API 刪掉並從伺服器 API 確認 collection 數量（已確認三個 KB 正常：金酒 17、格上 11、中華汽車 22+14）。工具在伺服器行程內執行時沒有這問題。尚未用真模型端到端測試。(2) 三個試辦群組 `permissions.workspace.knowledge=true`（sharing 全關），三個 KB 的 access grant 改成同名群組 read + write。Open WebUI 的 write 不分新增／刪除：可刪檔、刪整個 KB、把存取清空（`sharing.knowledge` 關閉時非空的 grants 會 403，但空的 `[]` 會通過）。使用者 2026-12-11 明確接受這個風險；變更前備份在 `C:\ai-hub-backups\manual-20261211-214504-知識庫開放新增\`（access_grant 與群組權限 CSV）。
- **改圖（2026-12-11）**：Open WebUI 0.13.4 只在模型名稱符合 `IMAGE_URL_RESPONSE_MODELS_REGEX_PATTERN`（預設 `^gpt-image`）時才不送 `response_format`。我們的生圖選項是中文別名，改圖（`/images/edits`）因此一直帶 `response_format: b64_json`，OpenAI 回 400 Unknown parameter（12-09 起所有 `aimage_edit` 都失敗；生圖成功是因為 LiteLLM 在 generation 路徑會自己拿掉）。`docker-compose.yml` 設 `^(?!dall-e)` 修正；回應仍是 b64_json，Open WebUI 兩種格式都能處理。
- **去背素材（2026-12-18）**：圖片選單多一個 `Transparent(PNG)$0.04-0.05`（Open WebUI `images.connections` 的 `cutout` 連線，生圖＋改圖都勾，size 1024x1024、edit_size 空、params 空）。0.13.4 的 `image_edits()` 只有 `form_data.background` 才送 background，而 `edit_image` 工具與聊天流程都不帶；連線 params 只套用在生圖。所以 `background: transparent`、`output_format: png`、`quality: medium` 寫在 `litellm/config.yaml` 該 model 的 litellm_params，LiteLLM 生圖、改圖都會帶上（2026-12-18 實測兩條路徑都回 RGBA）。名稱要英文（x-litellm-model-group 標頭）。`edit_image` 用的是同仁在圖片選單選的模型（`get_requested_image_model`），有 image_edit 能力才用，否則退回 `images.edit.default_model`。Open WebUI `model` 表有同名停用的一筆。gpt-image-2.6-flare 支援透明背景（gpt-image-2 的 preview 曾被撤回，換模型時要重測）。是重新畫，不是剪下；需要保留原像素的拆分請另做工具。
- **改圖第二個問題（2026-12-11）**：LiteLLM 1.108.17 的 `Router.set_response_headers` 把 model group 名稱放進 `x-litellm-model-group` 回應標頭，starlette 用 latin-1 編碼標頭，中文 model group 名稱在 `/v1/images/edits` 會丟 UnicodeEncodeError（500）。這發生在 OpenAI 已回傳、已記帳之後（spend log 是 success、每次約 $0.115，圖片遺失）。生圖路徑不受影響。修法：LiteLLM 加 ASCII 的 `gpt-image-edit`（同 anchors），Open WebUI 圖片設定新增連線 `edit`（只開 image_edit、model_ids `[gpt-image-edit]`），五個中文連線關掉 image_edit，`IMAGE_EDIT_DEFAULT_MODEL=edit:gpt-image-edit`。`resolve_image_model` 對工具呼叫是 strict=False：同仁選的中文模型不能改圖時會回退到改圖預設。設定用管理 API `POST /api/v1/images/config/update`（Config 每次從資料庫讀，免重啟）。
- **生圖預設**：`litellm/config.yaml` 的五個名稱（自動／直式／橫式／方形／精修，名稱裡含尺寸與實測價格、半形無空格（選單約 185px 會截斷），例如 `橫式(1536x1024)$0.035`）都是 `gpt-image-2.6-flare` 的別名（YAML anchor 共用價格）；尺寸與 quality 設在 Open WebUI 圖片設定的五條連線（auto/portrait/landscape/square/hq），生成與改圖預設是 auto 那條。圖片選單只顯示模型 ID；選單依連線名稱分組，名稱不同就會多出灰色分組標題，所以五條連線名稱都是 `OpenAI 生圖`。選項後的「Generate and edit」由 Open WebUI 依能力自動顯示，關不掉（拿掉改圖能力才會消失）。腳本用連線 ID 找模型，不要寫死名稱。「自動」「精修」的連線尺寸是 1024x1024：原生工具 `generate_image` 的 `size` 參數由聊天模型依描述帶入並蓋過連線尺寸（不要設成 `auto`，OpenAI 會給 1312×1199 之類的尺寸）。這五個名稱在 Open WebUI 模型清單是停用的。舊名稱 簡報橫式、草稿 已於 2026-11-26 移除。
- **預算政策（管理者 2026-11-25 決定）**：LiteLLM 不設任何預算、不擋人也不擋專案。唯一的硬上限是 OpenAI 後台的全公司每月上限。每人（本月至今）與每專案（累計）只在儀表板標紅，提醒金額存在儀表板的 SQLite 設定（`person_monthly_alert`、`project_alerts`）。不要重新加回 LiteLLM 的 `max_end_user_budget_id`，除非管理者要求。

## 常用指令（在專案資料夾的 PowerShell）

```powershell
docker compose ps                      # 狀態
docker compose logs --tail 200 litellm # 看記錄
docker compose up -d                   # 啟動／套用設定變更
docker compose restart litellm         # 改完 litellm/config.yaml 後
.\scripts\setup.ps1                    # 第一次架設（可重複執行）
.\scripts\backup.ps1                   # 手動備份（本機資料夾＋公司 OneDrive 加密 zip）
.\scripts\set-cloud-backup.ps1         # 設定雲端備份（管理者親自跑：會顯示密碼）
.\scripts\unpack-backup.ps1 -Zip <zip> # 解開雲端加密備份，再用 restore.ps1 還原
.\scripts\add-model.ps1 -Name <代號> -InputPrice <$/1M> -OutputPrice <$/1M> [-CachedPrice] [-Description]
.\scripts\add-model.ps1 -Name <代號> -Remove
.\scripts\acceptance-test.ps1          # 驗收測試（約 $0.04；-NoImage 約 $0.001）
```

`acceptance-test.ps1` 把 `scripts/acceptance_test.py` 複製進 open-webui 與 dashboard 容器分階段執行：虛構帳號 `acceptance-a/b@example.com`、群組「驗收測試-甲／乙」（description 有標記，清除時只刪有標記的），核對 `dashboard/app/data.py` 的 `fetch_rows` 歸屬，最後刪除帳號、對話、資料夾、圖片檔與群組，並在 postgres 容器刪除這兩個測試帳號的 `LiteLLM_SpendLogs`、`LiteLLM_DailyEndUserSpend`、`LiteLLM_EndUserTable` 紀錄（儀表板不留測試資料）。改外掛規則或儀表板歸屬邏輯時，預期結果表要一起改。

備份：`backup.ps1` 每天 12:30（工作排程器）做本機資料夾 `C:\ai-hub-backups\<stamp>`；`.env` 有 `BACKUP_CLOUD_DIR` 時再用 Windows 內建 `tar.exe` 做 AES-256 zip（密碼 `BACKUP_ZIP_PASSWORD`，經 `_common.ps1` 的 `Invoke-Tar` 傳，不印出），解開比對雜湊後搬進公司 OneDrive 資料夾，再用 Shell 屬性 `System.StorageProviderState`（4＝待上傳、2＝已同步）等上傳。只接受公司帳號的 OneDrive（登錄檔 `OneDrive\Accounts\Business*`）；主機上另有個人 OneDrive，不要用。結果寫到 `C:\ai-hub-backups\backup-status.json` 並複製到儀表板 `/data/backup-status.json`，`dashboard/app/backup_status.py` 據此只對管理者顯示提醒。`restore.ps1` 的還原前安全備份用 `-NoCloud`（不做雲端、不改狀態）。

新增／移除聊天模型一律用 `add-model.ps1`（管理者也是用它）：它把區塊插在 `litellm/config.yaml` 的 `# [add-model.ps1]` 標記行上方（不要刪那一行）、重啟並在失敗時還原、用 `model-test@ai-hub.local` 發測試確認花費非 0，再用 Open WebUI 容器內的 `Models` / `AccessGrants` 把模型設為公開。圖片模型 `gpt-image` / `nano-banana` 不走這個腳本。

## 不能做的事

- **不要**執行 `docker compose down -v`、`docker volume rm`、`docker system prune --volumes` 或任何會刪除 volume 的指令。
- **不要**把 LiteLLM 的 4000 埠或 PostgreSQL 對外開放（不要改成 `0.0.0.0` 或加 port）。
- **不要**印出、記錄、提交 `.env` 內容或任何金鑰；`.env` 不進 git。文件只寫「存在哪個檔案、由誰保管」。
- **不要**更換 `LITELLM_SALT_KEY`、`WEBUI_SECRET_KEY`（舊資料會讀不出來）。
- **不要**使用 `latest`、`main-stable` 等浮動映像標籤；一律「版本號 + digest」。LiteLLM 在 2026-10 發生過 `latest`／`main-stable`／`v1.107.0` 遭植入惡意程式事件。
- **不要**設定 Windows 自動登入；改電源、網路、防火牆、路由器前先問管理者。
- **不要**讓儀表板帳號讀對話：`dashboard_ro` 只授權 `LiteLLM_SpendLogs` 的統計欄位（不含 messages / response / proxy_server_request）與 Open WebUI `"group"` 的 `name` 欄位（見 `scripts/grant-dashboard-readonly.ps1`）。
- 會產生 API 費用的測試，先告知管理者；只用虛構資料。

## 升級

1. 先 `.\scripts\backup.ps1`。
2. 到 GitHub releases 確認新版本的發佈說明（特別是資料庫遷移）。
3. 取得新版本 digest，改 `docker-compose.yml` 的 `image:`（版本號與 `@sha256:` 都要改）。
4. `docker compose up -d`，確認 `docker compose ps` 全部 healthy，再跑 `.\scripts\acceptance-test.ps1`（先告知管理者，約 $0.04）。
   - Open WebUI 0.13.5（2026-11-25）暫緩：對話儲存不可逆轉換、資料夾大改。等修正版且發佈滿兩週。
5. 若儀表板出現「沒有權限」：`.\scripts\grant-dashboard-readonly.ps1`。
6. 有問題：把 `image:` 改回舊版本，`docker compose up -d`；資料庫遷移不能倒退時，用 `restore.ps1` 還原升級前的備份。

## 檔案地圖

```
docker-compose.yml               四個服務
.env.example                     設定範本（真正的 .env 不進 git）
litellm/config.yaml              模型清單、記帳設定
postgres/init/                   第一次建立資料庫與帳號（必須是 LF 換行）
openwebui/functions/             專案選單外掛（貼到 Open WebUI 管理者面板）、過濾器「圖片放進程式碼沙盒」（用 scripts/install-function.ps1 安裝）
openwebui/tools/                 「產生檔案」「加入專案知識庫」「圖片處理」工具（用 scripts/install-tool.ps1 安裝）
openwebui/skills/、prompts/      技能「廣告視覺設計」與範本「/廣告圖」（用 scripts/install-content.ps1 安裝）
dashboard/                       中文儀表板（app/data.py 統計邏輯、app/main.py 路由）
scripts/                         PowerShell：setup、新增/移除模型、安裝工具、備份（含雲端加密）、還原、主機檢查
維運手冊.md / 同仁使用說明.md    給人看的文件
```
