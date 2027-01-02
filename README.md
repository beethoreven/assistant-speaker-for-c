# 中文

## assistant-speaker-for-c（語音助教）— 幫 Claude Code 說話的桌面小助手

語音助教是一個浮在桌面上的 2D 人物，會把 Claude Code 的回覆說出來、對嘴、換表情，也可以在它旁邊對 Claude 說話、回答問題。人物自己做：給一張參考圖，照著步驟就能變成會動的角色。另外還有可以自己選要不要開的功能：備份自己的設定、專案和 skill，交接紀錄，用量統計，語言檢查。

需要能用的 [Claude Code](https://code.claude.com/docs/en/setup)（終端機或桌面版的 Code 頁）；只有 Claude 的聊天不能用。從人物旁邊開新對話、打開休息中的對話，要有桌面版。這是個人做的獨立工具，跟 Anthropic 沒有關係。

**直接下載來用**：到[最新版](https://github.com/beethoreven/assistant-speaker-for-c/releases/latest)選自己電腦的檔案，安裝步驟在 [Part B-0](#part-b-0-用安裝檔安裝)。

| 電腦 | 檔案 |
|---|---|
| Mac，Apple 晶片（M 系列） | `…-mac-arm64.dmg` |
| Mac，Intel | `…-mac-x86_64.dmg` |
| Windows 10（1809 以上）、11，64 位元 | `…-windows-x64.exe` |

這份文件分成兩個獨立的部分，請依需求閱讀：

- **[專案報告](#專案報告)**：每個功能是什麼、為什麼這樣設計、有哪些限制
- **[架設 SOP](#架設-sop--setup-guide)**：在一台新的 Mac 或 Windows 上從零裝好，並還原舊電腦的全域設定

這兩部分刻意分開，不要交叉閱讀；報告是背景知識，SOP 是操作手冊。

---

## 專案報告

### 這是什麼

語音助教不是另外包一層的 agent。它的每個功能都直接做成 Claude Code 本身的擴充：hook（Claude 回完話、使用者送出訊息、用了某個工具時自動執行的程式）、skill（說到特定的話或打 `/指令` 才會執行），以及系統排程（Mac 的 launchd、Windows 的工作排程器）。這是刻意的：就算之後外面再包一層介面，底層仍然是 Claude Code，這些功能可以直接沿用。

| 功能 | 形式 | 做什麼 |
|---|---|---|
| 語言檢查 | Stop hook | 回覆英文佔七成以上或簡體字太多時，退回請 Claude 用繁體中文重寫；沒有人在看的 `claude -p` 和整則是 JSON 的回覆不檢查 |
| 朗讀 | Stop hook＋`/speak` | 用微軟神經語音念出回覆裡三個固定區段 |
| 念步驟名稱 | PostToolUse hook | 任務清單換到下一步時念「開始下一步：某某」；要先打開「朗讀」才能開 |
| 交接紀錄 | Stop hook＋`/handoff` | 每次回完話留一份精簡交接檔，新 session 說「接續上次的工作」就能接手；另外每天各留一份，給工作日誌用。在專案的 `.claude/worktrees/` 底下（Claude Code 開 worktree 的地方）開的對話，算在原本的專案。也有跨 session 的待辦清單 |
| 控制台 | 桌面人物 App 的視窗 | 按人物右上角的光球，或輸入 `/assistant-speaker-for-c dashboard` 打開：「總覽」看功能開關、備份結果、待辦和今天的工作，也能直接開關功能、立刻備份；「互動」頁籤放朗讀的開關、正在念什麼、選聲音與試聽、語速與停頓；「Skill」頁籤列出所有全域 skill 與說明，依兩層分類篩選（分類自己編，存在狀態資料夾的 `skill-categories.json`，選好備份位置後會在自己的幾台電腦之間自動同步），可以勾選後下載成安裝包；「用量」頁籤列出每個資料夾底下各對話用了多少 token、約占 5 小時與週上限多少，點開看細節 |
| 桌面人物 | Mac 與 Windows 的 App（[mac/](mac)、[windows/](windows)） | 浮在畫面上的 2D 角色：把回覆說出來、對嘴、換表情，可以在旁邊對 Claude 說話、回答它的問題；控制台是同一個 App 的原生視窗 |
| 建模 | 控制台的「建模」頁 | 給一張參考圖，照著提示詞到 ChatGPT 生圖，再把圖放回來，就自動切成圖層、綁定成桌面人物。切圖漏掉或畫錯的部分會照原圖補回來。可以再給第二張（同一張、閉著眼睛和嘴巴），眨眼和閉嘴就照那張；做好之後才補也行，不用重新切圖 |
| 匯出、匯入模型 | 控制台的「建模」頁；匯出在角色的「管理」裡 | 把一個角色存成一個 `.asfcm` 檔案傳給別人，裡面有模型、頭像、名字、個性與表情設定、配的是哪個聲音。對方點兩下、或拖進「匯入模型」就能用，不用建模；重名會在後面加編號，不會蓋掉原本的。參考圖、提示詞、畫風規格、金鑰都不在裡面；語音檔也不在，對方用自己的金鑰或自己下載 |
| 人物與設定備份 | 控制台的「建模」頁；打開「全域備份」後，設定每天中午也會自動備份 | 把做好的角色、畫風規格和語音助教的設定推到你自己 GitHub 上的私人 repo，換電腦時拿得回來。做到一半的角色放在 `records-<平台>` 分支，只留最新一份；交接與用量紀錄含有對話內容，打開「備份交接與用量紀錄」才會備份 |
| 總開關 | `/assistant-speaker-for-c` | 列出所有功能（開關、用途、檔案、上次執行時間），開關單一功能或全部。全新安裝只開小助手（人物、朗讀、建模），備份、交接、用量、語言檢查自己選 |
| 工作日誌 | `/work-journal` | 叫了才跑，讀某一天所有專案的交接紀錄，整理成工作日誌 |
| 金鑰檔防護 | PreToolUse hook＋`/auto-block-credential` | 預設關。Claude 可以找 `.env`、簽章檔、SSH 私鑰這些檔案（檔名、在不在、哪裡提到），不能打開、複製或修改；真的需要時由你暫時開放一段時間 |
| token 紀錄 | `/start-record-token`、`/stop-record-token` | 記錄一段工作花了多少 token，估計約占 5 小時上限與週上限多少，寫進 `token_record.md` |
| 全域備份 | 排程＋`backupctl` | 每天中午 12:00 把全域設定整理進 `global_backup/<平台>/`（每台電腦一份：mac、windows，同一種系統的第二台是 mac-2、windows-2），有變更才提交並推送 |
| 手動備份 | `/assistant-speaker-for-c-backup` | `global` 是全域備份；給專案名稱就把那些專案的 CLAUDE.md、專案層級 skill 和 hook 備份到 `project_backup/<平台>/`，可以一次帶多個；沒有用 git 的專案，整個資料夾都備份 |

### 系統架構

```
assistant-speaker-for-c/
├── assistant-speaker-for-c-backup/  ← 空的：從這裡執行的話，你的備份會放進來，不會推到這個 repo
├── mac/                             ← Mac 版的 App（Rust、SwiftUI）、一鍵安裝、做安裝檔
├── windows/                         ← Windows 版的 App（C#、WPF）、一鍵安裝、做安裝檔
└── shared/                          ← 兩個平台共用的
    ├── assistant_speaker_for_c/     ← 所有邏輯（hook 只是薄薄一層，呼叫這裡）
    ├── hook-scripts/                ← 掛在全域 settings.json 的 hook 進入點
    ├── skills/                      ← skill 本體，用連結裝到 ~/.claude/skills/
    ├── mod/                         ← 把每個對話接到 App 的 Claude Code 外掛
    ├── assets/                      ← 圖示和表情表
    ├── scripts/                     ← 兩個平台做安裝檔時都會用到的步驟
    └── tests/
```

執行時的狀態（朗讀開關、選的聲音、總開關、交接紀錄、事件紀錄）放在 `~/.local/state/assistant-speaker-for-c/`，微軟語音金鑰放在 `~/.config/assistant-speaker-for-c/azure.env`，兩者都不進 repo。備份放在你自己 GitHub 上的私人 repo `assistant-speaker-for-c-backup`，不會進這個公開的 repo：幾台電腦共用同一份，每台自己的設定在裡面分開放。從這裡執行的話，`assistant-speaker-for-c-backup/` 資料夾就是那個 repo 在你電腦上的樣子，打開就看得到備份了什麼；用安裝檔的，放在狀態資料夾裡。交接紀錄保留 90 天，待辦清單不會自動刪除。

有不想讓備份和用量統計讀到的專案，可以列在 `~/.config/assistant-speaker-for-c/off-limits.txt`：一行一個，寫專案資料夾名稱或完整路徑，`#` 開頭是註解。

### hook 絕不能擋住 Claude

Claude Code 的 hook 如果以結束碼 2 結束，會擋住 Claude 停下來或擋住使用者送出的訊息。一個壞掉的全域 hook 會讓每一個專案的每一個 session 都卡住。所以每支 hook 的最外層都吞掉所有例外、一律以 0 結束，settings.json 裡的指令結尾也加了 `|| true`（Windows 沒有 Git Bash 時由 PowerShell 執行，結尾是 `exit 0`）；真的要退回時，只透過標準輸出的 JSON。錯誤會寫進狀態資料夾的 `error.log`，不會無聲無息地壞掉。

### 語言檢查怎麼判斷簡體

不能用「轉成繁體後有沒有字變了」來判斷：簡轉繁工具會把台灣正常使用的「台」轉成「臺」，把「干擾」誤轉成「幹擾」。現在的做法是比較「只在簡體出現的字」和「只在繁體出現的字」的比例，並排除台灣常用字。英文比例則用英文單字數對中文字數，不用字母數，避免一個長單字就被判定成英文。使用者明確要求英文或簡體時放行；每則回覆最多退回一次，避免無限循環。

沒有人在看的自動執行（`claude -p`）和整則是 JSON 的回覆不檢查：那是給程式讀的，重寫之後對方會讀不懂。某個專案不要檢查，就在那裡把環境變數 `ASSISTANT_SPEAKER_FOR_C_LANGCHECK` 設成 `off`；全部都不要，說「/assistant-speaker-for-c off 語言檢查」。

### 朗讀只念三個固定區段

Claude 的回覆常夾著程式碼、表格和過程說明，整則念出來很冗長。朗讀開啟時，UserPromptSubmit hook 會提醒 Claude 把要念的內容放在三個固定標題底下（「我做了什麼」「我沒做什麼」「需要你做什麼」），Stop hook 只念這三段。這是刻意由 Claude 在輸出時分好段，而不是由程式事後分析內容挑重點。

語音用微軟語音服務的神經語音，有五十多個聲音可以選：三個台灣聲音曉雨（女，預設）、曉臻（女）、雲哲（男），其他是會講台灣國語的多語聲音，它們也能念整句的英文、日文等外文。在控制台「互動」頁籤的選單換，按「試聽」會用選單上的聲音念「試聽內容」框裡的文字，內容可以自己改（最多 5000 字，會記住），留空就念預設的範例；也可以用 `/speak voice 雲哲` 換。換了之後所有 session 從下一次朗讀開始生效。回覆會切段，邊產生邊播；每段頭尾的靜音固定歸零，不然段與段之間會多出將近一秒的停頓。沒有金鑰、或某段產生失敗時，剩下的改用系統內建的聲音，已經念過的不重念。斷網、逾時、伺服器錯誤會先重試最多 2 次；金鑰錯誤和超過用量不重試，原因顯示在控制台的「互動」頁。試聽失敗時不會換聲音，只在畫面上顯示原因。

選單上的聲音可以自己增減：在「互動」頁籤按「管理聲音」，第一份清單是選單上的，按「刪除」就拿掉；第二份是可以加的（向微軟查你的區域有哪些），按「加入」就放進選單。也可以用 `/speak voice remove 雲哲`、`/speak voice add 雲哲`。微軟的聲音在雲端產生，電腦上沒有要刪的檔案；刪除會連記著它的設定一起清掉。

「這台電腦上的聲音」（欣然、安辰、博文）用 [PrimeTTS](https://huggingface.co/Luigi/PrimeTTS) 在本機產生：不用金鑰、不用連網、沒有字數上限，授權是 Apache-2.0。加入第一個時會下載約 160 MB（安裝後約 200 MB），需要 `uv`；三個都刪掉時，下載的檔案也會刪掉。清單存在狀態資料夾的 `voices.json`。

聲音的中文名稱與分組在 `shared/assistant_speaker_for_c/voices.py` 的 `VOICES`；加新的語音來源是寫一個模組並登記在 `SOURCES`。

### 念步驟名稱要自己記住清單

任務清單換到下一步時，工具的呼叫不會帶步驟名稱：桌面 App 只說「下一步」，終端機版只給編號。所以 hook 替每個 session 記住最近一份清單和目前在第幾步，才算得出要念哪一個名稱。只念名稱，不念過程說明。

### 總開關與「新功能預設關閉」

所有 hook 類功能的開關集中在一個開關檔。新功能一律預設關閉，使用者打開才生效；上線前就已經在跑的功能（語言檢查、交接紀錄、朗讀）預設維持開啟，避免更新後突然失效。朗讀有兩層：總開關打開以後，還要在各 session 用 `/speak on` 才會念。叫了才跑的 skill 沒有開關，`/assistant-speaker-for-c` 會另外列出。

### 金鑰檔防護：找可以，打開不行

Claude 做檢查時，常常會順手打開 `.env` 或私鑰看一眼，內容就進了對話紀錄。打開這個功能之後，每個動作執行前都會先看一次：

- **找可以**：列檔名、看在不在、搜尋哪裡提到，直接放行。
- **打開不行**：打開、複製、修改金鑰檔，或執行會把登入憑證印出來的指令，直接擋下，不跳視窗，工作不會停在那裡等你。Claude 會改用別的方法，真的做不了的那一步先跳過，最後告訴你。
- **暫時開放**：在 App 的總覽頁填時間，或自己輸入 `/auto-block-credential open 90`（分鐘，也可以寫 `2h`，最長 24 小時），時間到自動恢復。開放期間每次打開還是會先問你；子代理一律不行。
- **只有你能關掉或開放**：在 App 的總覽頁按，或自己輸入 `/auto-block-credential off`。Claude 不能執行這些開關，也不能改設定檔讓防護失效；其他設定照常可以改。

金鑰放在自己的資料夾、檔名認不出來的，把資料夾列在 `~/.config/assistant-speaker-for-c/secret-folders.txt`：一行一個，例如 `~/my-keys`，`#` 開頭是註解。裡面的檔案可以列，不能打開；這份清單 Claude 可以看，不能改。

hook 寫在 Claude Code 的全域設定檔裡就是開著，拿掉就是關著，所以沒打開的人不會多花任何時間。被擋的指令和檔名都不會寫進紀錄。

它防的是順手去讀，或被擋之後換個寫法再試，**不保證金鑰絕對不會外流**：

- 只認得常見的檔名和指令。改過名的檔案、程式自己去讀再印出來，看不到。
- 另外開一個不載入設定的 Claude Code（例如加上 `--settings`、`--bare`），不受這個防護管。
- 用程式拼出路徑去改設定檔，擋不住。
- 你准許 Claude 操控電腦時，它按得到 App 裡的開關，跟你自己按分不出來。
- 「最後列出沒做的事」要靠 Claude 照做。

### 背景服務只在這台電腦上、而且外面的網站動不了它

背景服務是一個只聽本機（127.0.0.1）的小伺服器，登入時自動啟動，只給 App 的控制台和指令用，沒有網頁。它讀寫的是跟 `/assistant-speaker-for-c`、`/speak` 同一份狀態檔，所以控制台看到的和用講的查到的永遠一致。它能開關功能、觸發備份，所以刻意擋了三件事：只接受網址是 127.0.0.1 或 localhost 的請求，避免惡意網站把自己的網域指到這台電腦；瀏覽器送來的一律不理，會改東西的請求還要帶一個特定的標頭，別的網站的網頁送不出這種請求；讀寫資料都要帶著只有你的帳號讀得到的權杖，同一台電腦的其他帳號看不到、也改不了。權杖每次啟動都會換。同一時間只有一個帳號的背景服務能用，另一個帳號的 App 會說明埠被占用了。控制台的版面照「先一句總評、再細節」的原則：最上面一句話說現在正不正常，顏色只用來表示狀態。

### token 用量怎麼換算成「占上限幾 %」

Anthropic 沒有公布方案上限等於多少 token，官方只給整個帳號的百分比，而且只有整數。所以分兩步算，全程是純計算，不呼叫模型：

1. **這段工作用了多少**：加總這個對話（含子代理）紀錄檔裡的用量，照 API 價目換算成美元當共同單位，因為讀快取、寫快取和輸出的價格差很多。同時開著的其他對話不會混進來。
2. **官方的百分比分給誰**：對話開著時，Claude Code 每一輪結束都會主動提供官方百分比，外掛把它記下來（不另外問，不花額度；要打開「跟人物對話」）。官方每增加一段，就照那段時間各次呼叫的用量分下去，所以對話加起來等於專案，專案加起來再加「別處」等於官方的數字。

占比寫成小數，1 代表整個上限。不拿過去的比例推算，因為同樣的用量，不同時候占的百分比可以差兩成以上；只有還沒收到官方百分比的期間才用比例估。官方增加了、這裡卻沒有用量，就算「別處」（例如 Claude 的聊天）；聊天和 Claude Code 同時用的時候分不出來。限制：對話紀錄的格式不是公開介面，Claude Code 改版後可能要跟著修；部分背景呼叫不寫進紀錄，token 會少算一些。換方案後要執行 `tokenctl plan-changed` 重新校正。

官方百分比是整個帳號的，所以有好幾台電腦在用時，要每台都打開「用量在幾台電腦之間同步」，不然別台用掉的會算到這台的對話上。它把每個對話的標題、專案名稱和每 10 分鐘的用量放在備份的私人 repo（`refs/usage/<電腦代號>`，不是分支，只留最新一份），不含對話內容。每小時檢查一次，有新用量才上傳；失敗就下一個小時再試，每次都是最近 31 天的整份，成功一次就全部補齊。同名的資料夾算同一個專案。

控制台的「用量」頁用同一套計算，打開時才讀檔，不花 token。Codebase 資料夾底下的每個專案都會自動算進去，子資料夾、submodule 裡的對話算在同一個專案；放在別處的專案，用過 `/start-record-token` 才會算。列為不碰的資料夾不讀。沒有官方百分比的時候，「最忙 5 小時」照官方規則模擬 5 小時窗口（第一則訊息起算，滿 5 小時後重開）。

Claude Code 預設約 30 天會清掉舊的對話紀錄，所以每週結束後會把用量存成小摘要永久保留（總開關的「每週用量總結」，預設關閉）。

### 備份為什麼要整理過，而不是直接複製

備份的目的是讓一台新電腦上的 Claude 讀了就知道怎麼還原，所以 `global_backup/` 有固定的資料夾結構，README 和 `MANIFEST.json` 寫明每一項原本在哪、做什麼用、怎麼還原，`backupctl restore` 也讀同一份清單。

- **家目錄路徑換成代號**：檔案裡的家目錄路徑換成 `{{HOME}}`，還原時換回新電腦的路徑。記憶資料夾原本用編碼過的完整路徑當名稱，備份時改成專案名稱。
- **祕密掃描**：備份前會掃描每個檔案，看起來有金鑰或權杖的就跳過。這是比對常見的寫法，不保證每一種都認得，所以不要把金鑰寫進 skill、記憶或 CLAUDE.md。記憶檔和專案備份另外掃描本機資訊（區域網路位址、個人信箱等），有的話也跳過。全域備份跳過的檔案記在 `SKIPPED.md`，並跳出系統通知；專案備份的記在那個專案備份的 README。
- **有變更才提交**：每次都整個重建，但只有內容真的變了才提交，而且只提交備份資料夾，不會順便提交工作中的其他檔案。
- **每台各自存**：同一個 repo 底下 `mac/`、`windows/` 分開，同一種系統的第二台自動用 `mac-2/`、`windows-2/`，每台只重建、提交自己的資料夾。備份在狀態資料夾裡專用的 clone 做，對齊遠端的 main、提交後直接推上去，不碰你正在開發的任何資料夾；另一台剛好先推了，就接在它後面再推一次。同一種系統的另一台，備份可以拿來還原；不同系統的只能預覽（`restore --from`），因為路徑與 hook 指令不同。
- **下載回來比對過才算成功**：推上去之後，從 GitHub 重新下載，逐檔跟這台的原檔比。全部一樣才會說備份成功，並寫出核對了幾個檔案；有不一樣或不見的，就說失敗並列出檔名。
- **只推到私人的 repo**：備份位置由你自己選，沒選就不備份，也不會改推到程式自己的 repo。每次推送前都再確認一次目的地還是私人的，是公開的或確認不了就停下來。
- **刻意不備份**：對話紀錄（太大也太私人）、快取、`~/.claude.json`（可能含權杖）、你填的金鑰（微軟語音、Claude API、Hugging Face）。
- **沒有用 git 的專案整個備份**：這種專案的檔案只有這台電腦有，所以備份專案時整個資料夾都放上去。放在同一個 repo 的 `refs/files/<平台>/<專案>`，不在分支上，下載 repo 時不會多抓好幾 GB。只傳改過的檔案，分批傳，中斷了下次接著做；可以重新安裝的（node_modules、.venv 等）、看起來有金鑰的、超過 90 MB 的檔案不放，一個專案最多 5 GB。
- **漏了什麼也要留下紀錄**：電腦壞了就查不到原本有什麼，所以全域備份時同時寫下 `REDO.json`：有哪些專案和下載的網址、哪些地方有金鑰檔、連了哪些 MCP、裝了哪些外掛。只記名稱，不記內容。還原時列出這台還缺的，也可以用 `backupctl redo` 看。

### 檔案結構

| 路徑 | 內容 |
|---|---|
| `shared/hook-scripts/stop_hook.py` | 語言檢查、交接紀錄、朗讀 |
| `shared/hook-scripts/prompt_hook.py` | 朗讀開啟時提醒 Claude 用三個固定標題分段 |
| `shared/hook-scripts/step_hook.py` | 念步驟名稱 |
| `shared/hook-scripts/credential_hook.py`、`shared/assistant_speaker_for_c/credential_*.py`、`credentialctl.py` | 金鑰檔防護：判斷、拆開 bash 和 PowerShell 的指令、開關 |
| `shared/assistant_speaker_for_c/langcheck.py` | 英文比例與簡體判斷 |
| `shared/assistant_speaker_for_c/speech.py`、`azure_tts.py` | 朗讀的播放控制與微軟語音 |
| `shared/assistant_speaker_for_c/voices.py` | 可以選的聲音、目前選的聲音、每個人物上次用的聲音 |
| `shared/assistant_speaker_for_c/sections.py` | 三個固定區段的定義與擷取 |
| `shared/assistant_speaker_for_c/handoff.py` | 交接紀錄與待辦清單 |
| `shared/assistant_speaker_for_c/features.py`、`consolectl.py` | 總開關與 `/assistant-speaker-for-c` 控制台 |
| `shared/assistant_speaker_for_c/steps.py` | 任務清單的步驟追蹤 |
| `shared/assistant_speaker_for_c/backup.py` | 全域備份、專案備份、還原、每日排程 |
| `shared/assistant_speaker_for_c/install.py` | 安裝：skill 連結、把 hook 合併進 settings.json |
| `shared/assistant_speaker_for_c/winsched.py` | Windows 工作排程器（每日備份、背景服務常駐） |
| `shared/assistant_speaker_for_c/dashboard.py` | 背景服務：控制台的資料和動作，加上定時的清理 |
| `shared/assistant_speaker_for_c/skills.py` | 列出全域 skill、打包安裝包 |
| `shared/assistant_speaker_for_c/avatar.py` | 跟桌面人物 App 的接點 |
| `shared/assistant_speaker_for_c/modeling/` | 建模：提示詞、檢查圖、切圖、修圖、綁定、角色個性 |
| `shared/assistant_speaker_for_c/github.py`、`full_restore.py` | 登入 GitHub、選備份位置；從備份一次拿回全部 |
| `shared/assistant_speaker_for_c/project_files.py`、`project_restore.py`、`redo.py` | 沒有用 git 的專案整個備份；把專案備份放回專案資料夾；換電腦要自己重做的清單 |
| `shared/assistant_speaker_for_c/modeling/merge.py` | 兩台電腦共用一份人物備份時，逐檔判斷是哪一邊改的：備份比較新就不蓋掉，兩邊都改過就請使用者選 |
| `shared/assistant_speaker_for_c/category_sync.py` | skill 分類在幾台電腦之間自動同步：逐個 skill 判斷是哪一台改的，同一個 skill 兩台放得不一樣就請使用者選 |
| `mac/`、`windows/` | 桌面人物、控制台與第一次設定的 App，說明見 [shared/README.md](shared/README.md) |
| `mac/scripts/`、`windows/scripts/`、`shared/scripts/` | 做 Mac 與 Windows 的安裝檔、集中第三方授權 |
| `shared/assistant_speaker_for_c/claude_code.py`、`updates.py` | App 打開時檢查有沒有 Claude Code、有沒有新版 |
| `shared/skills/` | `speak`、`handoff`、`assistant-speaker-for-c`、`assistant-speaker-for-c-backup`、`work-journal`、`start-record-token`、`stop-record-token`、`auto-block-credential` 八個 skill。除了 `assistant-speaker-for-c` 和 `speak`，其他跟著總開關出現、消失 |

### 已知限制

- 支援 macOS 與 Windows 10/11。Linux 沒有測過。
- repo 搬家後要重新執行安裝程式：settings.json 裡的 hook 指令寫的是安裝當時 repo 的位置。
- 專案資料夾在控制台的「設定」頁選；沒選過時，從 repo 執行的猜是 repo 的上一層，從安裝檔裝的猜是 `~/Codebase`。
- 念步驟名稱要 Claude 有列任務清單才會念：認得桌面 App 的任務清單，和終端機版的 TaskCreate、TaskUpdate（較舊的是 TodoWrite）。終端機版搭配較新的模型時，Claude Code 預設不提供這些工具，所以不會念；要用的話，打開 Claude Code 之前把環境變數 `CLAUDE_CODE_ENABLE_TODO_TOOLS` 設成 `1`（[官方說明](https://code.claude.com/docs/en/tools-reference#task-tool-availability)）。
- Windows 沒有裝 Git for Windows 時，`/assistant-speaker-for-c`、`/speak` 這些 skill 和備份不能用；朗讀、語言檢查、交接紀錄照常，要念哪些對話改在控制台的「互動」頁選。
- 微軟語音用免費方案，每月有字數上限，超過就改用內建聲音。電腦沒有裝中文的系統聲音時，內建聲音念不出中文，控制台的「互動」頁會說明。
- 建模的切圖用 Hugging Face 上免費的服務，有次數限制，圖會傳到那個網站。
- 本機資訊掃描是用樣式比對，可能誤判：例如記憶檔裡只是寫到一個公開的信箱，也會被跳過。
- 排程任務的時間表存在 Claude 桌面 App 裡，備份只有任務內容，還原後要在 App 裡重新建立。
- 同一台電腦的兩個使用者帳號不能同時使用：背景服務用固定的埠，後開的那個帳號會看到說明，連不上別人的。
- 每台電腦的備份位置認的是一個隨機代號。用系統移轉之類的方式把整個資料夾複製到新電腦，兩台會共用同一個位置，所以舊的那台不要再繼續備份。
- 背景服務和 App 擋的是別的帳號和外面的網站。用你自己的帳號執行的程式，本來就能做你能做的事，擋不住。

---

# 架設 SOP / Setup Guide

## Part A. 安裝工具

### 1. 安裝 Homebrew、uv、gh

Homebrew 是 macOS 的套件管理工具；uv 負責安裝這個專案要用的 Python 版本和套件；gh 是 GitHub 的命令列工具，用來登入 GitHub 和推送備份。

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

```bash
brew install uv gh
```

### 2. 登入 GitHub

```bash
gh auth login
```

照畫面選 GitHub.com、HTTPS，並同意用 GitHub 的帳號密碼來驗證 git。

### 3. 安裝 Claude Code 並登入

照官方說明安裝：https://code.claude.com/docs/en/setup 。裝好後開一次 Claude Code 完成登入，`~/.claude/` 資料夾會在這時建立。

## Part B-0. 用安裝檔安裝

只是要用、不改程式的話，用[安裝檔](https://github.com/beethoreven/assistant-speaker-for-c/releases/latest)就好，不用 clone，也不用另外裝 uv 和 Python（Part A 的 Claude Code 還是要有；GitHub 在設定視窗裡登入）。

下載後想確認檔案沒有被換過，就算它的 SHA-256，跟[下載頁](https://github.com/beethoreven/assistant-speaker-for-c/releases/latest)檔名旁邊的 `sha256:` 比對。發布後的檔案不能再更換。

```bash
shasum -a 256 ~/Downloads/assistant-speaker-for-c-*.dmg
```

```powershell
Get-FileHash "$HOME\Downloads\assistant-speaker-for-c-*.exe"
```

Windows 請先裝 [Git for Windows](https://git-scm.com/downloads/win)。沒有裝的話，朗讀、語言檢查、交接紀錄照樣可以用，但 `/assistant-speaker-for-c`、`/speak` 這些 skill 的指令是 bash 腳本，備份也要用到 Git，裝了才能用。沒有 `/speak` 時，要念哪些對話，在控制台「互動」頁的「哪些對話要念出來」選。

### Mac

1. 打開 `assistant-speaker-for-c-<版本>-mac-<晶片>.dmg`，把裡面的 App 拖到「應用程式」。
2. 從「應用程式」打開「語音助教」。安裝檔沒有經過 Apple 公證，如果是下載來的，系統會擋下：到「系統設定」→「隱私權與安全性」按「仍要打開」。
3. 在設定視窗按「開始設定」。這台沒有 Claude Code、或還沒登入的話，App 會先鎖住並說明怎麼弄，弄好按「再檢查一次」。只有 Claude 的聊天、沒有 Claude Code 是不能用的。
4. 選備份放在哪裡：按「用 GitHub 登入」，在瀏覽器輸入畫面上的代碼。這個登入可以讀寫你帳號裡所有的 repo，語音助教只用來放備份。第一次用會在你的帳號建立私人的 `assistant-speaker-for-c-backup`，全部的備份都放在裡面；以前備份過就沿用原本的。不想備份可以跳過，之後到控制台「設定」頁的「備份位置」再選。
5. 以前備份過的話，按「從備份拿回來」：先列出會補上和會改到什麼，還原後會自動執行、改變連線或放行權限的設定會另外標出來，也可以展開看會改到哪幾行，確認後一次拿回人物、設定、紀錄、自己寫的 skill、全域 CLAUDE.md 和 Claude 的記憶。這台已經有、內容不同的，勾起來才會換掉。微軟語音、Claude API 和 Hugging Face 的金鑰沒有備份，不在這台的話要重新填；看起來有金鑰的檔案也沒有備份。
6. 第一次裝的話，選還要打開哪些功能，再到「建模」頁做自己的人物。

更新時用新的安裝檔蓋掉舊的 App 再打開一次。檔案還沒複製完就打開也沒關係，它會說明，等複製完自己接著更新。要移除，用控制台「設定」頁最下面的「移除語音助教…」。你填的金鑰會留著，不要的話刪掉 `~/.config/assistant-speaker-for-c`。

用 GitHub 登入過的話，移除之後登入會留在這台電腦上。不要的話，到 https://github.com/settings/applications 的「Authorized OAuth Apps」撤銷「GitHub CLI」；其他電腦上用它登入的，可能也要重新登入。

### Windows（10 1809 以上、64 位元）

1. 從檔案總管打開 `assistant-speaker-for-c-<版本>-windows-x64.exe`，不要從 Claude 的視窗或終端機執行（有些防毒軟體會因此出問題）。安裝檔沒有簽章，跳出「Windows 已保護您的電腦」時按「其他資訊」→「仍要執行」。
2. 選安裝位置，按「安裝」。不用系統管理員。預設在 `%USERPROFILE%\.local\share\assistant-speaker-for-c`，可以改到別的磁碟；不要放在 `AppData` 底下，有些防毒軟體會攔下從那裡執行的程式。
3. 裝完會自動打開，在設定視窗按「開始設定」。
4. 以前備份過的話，按「從備份拿回來」。

更新時直接執行新的安裝檔，會裝到原本的位置。要移除，到「設定」→「應用程式」→「語音助教」按「解除安裝」；人物、設定、紀錄和你填的金鑰會留著，重裝可以接著用；不要金鑰的話，刪掉 `%USERPROFILE%\.config\assistant-speaker-for-c`。GitHub 的登入也會留著，取消的方法跟上面 Mac 的一樣。

### 自己做安裝檔

做好的放在 `mac/dist/`、`windows/dist/`。需要的工具與版本見 [shared/README.md](shared/README.md)；Windows 另外要有 [Inno Setup 7](https://jrsoftware.org/isdl.php)，在 Git Bash 執行，repo 資料夾的路徑不能超過 40 個字。

```bash
./mac/scripts/package-mac.sh
```

```bash
./windows/scripts/package-windows.sh
```

## Part B. 取得程式碼並安裝

### 1. clone

放在哪裡都可以；搬過位置之後要重新執行一次安裝。

```bash
mkdir -p ~/Codebase && git clone https://github.com/beethoreven/assistant-speaker-for-c.git ~/Codebase/assistant-speaker-for-c
```

### 2. 執行一鍵安裝

```bash
~/Codebase/assistant-speaker-for-c/mac/install.sh
```

它會：安裝 Python 3.14 和套件（uv 依照 `shared/.python-version` 自動下載對的版本）、把 `shared/skills/` 連結到 `~/.claude/skills/`、把 hook 加進 `~/.claude/settings.json`（原檔先備份成 `settings.json.bak-assistant-speaker-for-c-時間`）、裝好每天中午的備份排程與登入時啟動的背景服務。可以重複執行，已經裝好的不會重複加。

### 3. 放微軟語音金鑰（要用神經語音才需要）

1. 到 Azure 入口網站的語音服務資源：https://portal.azure.com/#browse/Microsoft.CognitiveServices%2Faccounts
2. 點進你的語音資源，左側選「金鑰和端點」，複製「金鑰 1」和「位置/區域」。
3. 建立金鑰檔並只讓自己讀得到：

```bash
mkdir -p ~/.config/assistant-speaker-for-c && touch ~/.config/assistant-speaker-for-c/azure.env && chmod 600 ~/.config/assistant-speaker-for-c/azure.env && open -e ~/.config/assistant-speaker-for-c/azure.env
```

4. 在打開的檔案裡寫兩行後存檔：

```
AZURE_SPEECH_KEY=<金鑰 1>
AZURE_SPEECH_REGION=<區域，例如 eastasia>
```

沒有放金鑰也能用，朗讀會改用 macOS 內建的聲音。

### 4. 桌面人物（選用）

用安裝檔裝，或照 [shared/README.md](shared/README.md) 自己建置。用安裝檔裝的話，在設定視窗按「先不要」，就會繼續用這份程式碼；按「開始設定」會改用安裝檔附的程式。

## Part B-W. Windows：取得程式碼並安裝

以下在 PowerShell 執行。例子用 `D:\`，換成你放專案的磁碟。**不要放在 `AppData\Local` 底下**：有些防毒軟體會把那裡剛產生的 exe 放進沙箱，嚴重時會藍屏。

1. 安裝 Git for Windows（https://git-scm.com/downloads/win ）與 GitHub CLI（https://cli.github.com/ ），然後登入 GitHub：

```powershell
gh auth login
```

2. 設定 uv 的快取與 Python 放的位置（只要設一次，之後開的視窗都有效）：

```powershell
foreach ($k in @{UV_CACHE_DIR='D:\DevTools\uv-cache'; UV_PYTHON_INSTALL_DIR='D:\DevTools\uv-python'; UV_PYTHON_BIN_DIR='D:\DevTools\uv-python\bin'; UV_TOOL_DIR='D:\DevTools\uv-tools'; UV_TOOL_BIN_DIR='D:\DevTools\uv-tools\bin'}.GetEnumerator()) { [Environment]::SetEnvironmentVariable($k.Key, $k.Value, 'User') }
```

3. 安裝 uv 到同一顆磁碟（安裝程式會把它加進 PATH）：

```powershell
$env:UV_INSTALL_DIR='D:\DevTools\uv'; irm https://astral.sh/uv/install.ps1 | iex
```

4. 關掉 PowerShell 再開一個新的，clone 並執行一鍵安裝：

```powershell
git clone https://github.com/beethoreven/assistant-speaker-for-c.git D:\Codebase\assistant-speaker-for-c
```

```powershell
powershell -ExecutionPolicy Bypass -File D:\Codebase\assistant-speaker-for-c\windows\install.ps1
```

它會：安裝 Python 3.14 和套件、用目錄連結把 `shared/skills/` 掛到 `~/.claude/skills/`、把 hook 加進 `~/.claude/settings.json`（原檔先備份）、在工作排程器建立每日備份與登入時啟動的背景服務。可以重複執行。

5. 微軟語音金鑰（要用神經語音才需要）：照 Part B 第 3 步拿到金鑰與區域，存成 `%USERPROFILE%\.config\assistant-speaker-for-c\azure.env`，內容同樣兩行。沒有金鑰時朗讀用 Windows 內建的聲音。

6. 桌面人物（選用）：用安裝檔裝，見 Part B-0。在設定視窗按「先不要」，就會繼續用這份程式碼；按「開始設定」會改用安裝檔附的程式。

## Part C. 還原舊電腦的全域設定

備份分機器存：`global_backup/mac/`、`global_backup/windows/`，同一種系統的第二台是 `mac-2/`、`windows-2/`。以下指令用這台自己的備份，這台還沒備份過就用同一種系統裡最近更新的（Windows 在 Git Bash 執行，路徑換成 `D:/Codebase/assistant-speaker-for-c/...`）。要指定用哪一份就加 `--from windows-2`；另一種系統的只能預覽，要用的項目手動挑。App 的「從備份拿回來」有好幾台可以選時，清單最上面會問要用哪一台的。

還沒選過備份位置的電腦，先登入 `gh`，再執行一次下面這行。它會沿用你帳號裡原本的備份，沒有就建立私人的 `assistant-speaker-for-c-backup`，並打開「備份」：

```bash
~/Codebase/assistant-speaker-for-c/shared/skills/assistant-speaker-for-c/backupctl place
```

1. 先預覽會寫入哪些檔案（不會改任何東西）：

```bash
~/Codebase/assistant-speaker-for-c/shared/skills/assistant-speaker-for-c/backupctl restore
```

2. 確認沒問題後真的還原。已經存在的檔案會先備份成 `.bak-時間`：

```bash
~/Codebase/assistant-speaker-for-c/shared/skills/assistant-speaker-for-c/backupctl restore --apply
```

3. 再執行一次安裝，確保 hook 還在（還原的 settings.json 可能蓋掉了剛才加的 hook）：

```bash
~/Codebase/assistant-speaker-for-c/mac/install.sh
```

Windows 在 PowerShell 執行：

```powershell
powershell -ExecutionPolicy Bypass -File D:\Codebase\assistant-speaker-for-c\windows\install.ps1
```

4. 備份不包含的東西要手動處理，清單在 `global_backup/<平台>/README.md` 的「沒有備份、要重新設定的東西」。

## Part D. 確認安裝成功

1. 重新開啟 Claude Code。
2. 跑測試（Windows：在 repo 的 `shared` 資料夾執行 `uv run pytest`）：

```bash
cd ~/Codebase/assistant-speaker-for-c/shared && uv run pytest
```

3. 在 Claude Code 輸入 `/assistant-speaker-for-c`，應該會列出所有功能和開關狀態；裝了 App 的話，再輸入 `/assistant-speaker-for-c dashboard`，應該會打開控制台。
4. 輸入 `/speak on`，再隨便問一個問題，應該會聽到回覆被念出來。
5. 要每天中午自動做全域備份：先登入 `gh`（`gh auth login`），再選備份位置（Windows 在 Git Bash 執行，路徑換成 `D:/Codebase/assistant-speaker-for-c/...`）：

```bash
~/Codebase/assistant-speaker-for-c/shared/skills/assistant-speaker-for-c/backupctl place
```

選好會自動打開「備份」；這次才新建備份 repo 的話，「全域備份」也一起打開。沿用原本備份的，再到 Claude Code 說「/assistant-speaker-for-c on 全域備份」。

## Part E. 環境變數總覽

都不是必填，不設就用預設值。

| 變數 | 必填 | 說明 |
|---|---|---|
| `ASSISTANT_SPEAKER_FOR_C_LANGCHECK` | 否 | 在某個專案設成 `off` 關掉語言檢查；設成 `no-simplified` 只關簡體檢查 |
| `ASSISTANT_SPEAKER_FOR_C_TTS` | 否 | 設成 `say` 強制用系統內建聲音 |
| `ASSISTANT_SPEAKER_FOR_C_AZURE_VOICE` | 否 | 指定微軟聲音的名稱，可以是清單以外的；設了它的 session 會蓋過選單選的聲音，控制台看不到這個設定 |
| `ASSISTANT_SPEAKER_FOR_C_VOICE` | 否 | 內建聲音的名稱：Mac 預設美佳；Windows 預設第一個台灣中文的 SAPI 聲音 |
| `ASSISTANT_SPEAKER_FOR_C_CODEBASE` | 否 | 放所有專案的資料夾，蓋過在設定頁選的 |
| `XDG_STATE_HOME` | 否 | 狀態資料夾的上層，預設 `~/.local/state` |
| `XDG_CONFIG_HOME` | 否 | 金鑰檔資料夾的上層，預設 `~/.config` |

---

# English

## assistant-speaker-for-c (語音助教) — a desktop character that speaks for Claude Code

語音助教 is a 2D character that floats on your desktop, speaks Claude Code's replies aloud with lip sync and expressions, and lets you talk to Claude and answer its questions beside it. You make your own character from a single reference picture. Optional features you can switch on: backups of your own settings, projects and skills, session handoff notes, usage statistics and a reply-language check.

It needs a working [Claude Code](https://code.claude.com/docs/en/setup) (terminal or the Code tab of the desktop app); Claude chat alone is not enough. Starting or reopening conversations from the character needs the desktop app. This is an independent personal project, not affiliated with Anthropic. The interface is in Traditional Chinese.

**Just want to use it?** Get the file for your computer from the [latest release](https://github.com/beethoreven/assistant-speaker-for-c/releases/latest), then follow [Part B-0](#part-b-0-install-from-the-installer).

| Computer | File |
|---|---|
| Mac with Apple silicon (M series) | `…-mac-arm64.dmg` |
| Mac with Intel | `…-mac-x86_64.dmg` |
| Windows 10 (1809 or later) or 11, 64-bit | `…-windows-x64.exe` |

This document has two independent parts:

- **[Project Report](#project-report)**: what each feature is, why it is designed this way, and its limits
- **[Setup Guide](#setup-guide)**: installing from scratch on a new Mac or Windows PC and restoring the old machine's global configuration

The two parts are deliberately separate: the report is background, the guide is a manual.

---

## Project Report

### What This Is

語音助教 is not a separate agent wrapper. Every feature is a native Claude Code extension: hooks (programs that run automatically when Claude finishes a reply, when the user sends a message, or after a given tool runs), skills (run when the user says certain things or types a `/command`), and system scheduled jobs (launchd on Mac, Task Scheduler on Windows). This is deliberate: if another interface is ever wrapped around it, Claude Code is still underneath and these features keep working.

| Feature | Form | What it does |
|---|---|---|
| Language check | Stop hook | Sends a reply back for a Traditional Chinese rewrite when over 70% of it is English or it contains too much Simplified Chinese; unattended `claude -p` runs and replies that are entirely JSON are not checked |
| Read aloud | Stop hook + `/speak` | Reads the three fixed sections of a reply with a Microsoft neural voice |
| Step announcements | PostToolUse hook | Says "starting next step: X" when the task list moves to the next step; needs read-aloud to be switched on first |
| Handoff notes | Stop hook + `/handoff` | Keeps a short handoff note after every reply so a new session can pick up the work, plus one note per day for the work journal. Conversations started under a project's `.claude/worktrees/` (where Claude Code puts worktrees) count toward the original project. Also a cross-session to-do list |
| Control panel | Window of the desktop character app | Opened with the orb at the character's upper right or `/assistant-speaker-for-c dashboard`: an overview of feature switches, backup results, to-dos and today's work, where features can be switched and backups started; the "互動" (Interaction) tab holds the read-aloud switches, what is being spoken, the voice menu with a preview button, and the speech rate and pause; the Skill tab lists every global skill with its description, filters them by a two-level category (your own, stored in `skill-categories.json` in the state folder and kept in sync between your computers once a backup location is chosen), and packages selected ones into an installable zip; the "用量" (Usage) tab lists the tokens each conversation used per folder, its estimated share of the 5-hour and weekly limits, and a breakdown on click |
| Desktop character | Mac and Windows app ([mac/](mac), [windows/](windows)) | A 2D character floating on the screen: speaks replies with lip sync and expressions, and lets you talk to Claude and answer its questions beside it; the control panel is a native window of the same app |
| Character making | The control panel's "建模" page | Give it a reference picture, generate the drawing in ChatGPT with the prepared prompt, put the result back, and it is cut into layers and rigged into a desktop character automatically. Parts the cutting step lost or drew wrong are restored from the picture. A second picture (the same drawing with eyes and mouth closed) is optional and is used for blinking and the closed mouth; it can be added after the character is finished, without cutting again |
| Export and import a model | The control panel's "建模" page; export is under a character's 「管理」 | Saves one character as a single `.asfcm` file to share: the model, portrait, name, personality and expressions, and which voice it uses. The recipient double-clicks it or drops it on 「匯入模型」, with no character making needed; a taken name gets a number and nothing is replaced. The reference picture, prompts, drawing style and keys are not in the file, and neither is any voice data: the recipient uses their own key or download |
| Character and settings backup | 「建模」 page of the console; settings also daily at noon once 「全域備份」 (Global backup) is on | Pushes finished characters, the drawing style and the plugin's own settings to a private repo in your own GitHub account, so a new machine can get them back. Unfinished characters go to the `records-<platform>` branch, which only ever holds the latest copy; handoff notes and usage records contain conversation content and are only included when 「備份交接與用量紀錄」 is on |
| Master switch | `/assistant-speaker-for-c` | Lists every feature (on/off, purpose, files, last run) and turns one or all of them on or off. A new installation starts with the assistant only (character, speech, character making); backup, handoff, usage and the language check are opt-in |
| Work journal | `/work-journal` | On request, turns one day's handoff notes across all projects into a work journal |
| Key file guard | PreToolUse hook + `/auto-block-credential` | Off by default. Claude may look for `.env` files, signing files and SSH private keys (names, whether they exist, where they are mentioned) but cannot open, copy or change them; you can allow it for a limited time when it is really needed |
| Token record | `/start-record-token`, `/stop-record-token` | Records how many tokens a stretch of work used, estimates its share of the 5-hour and weekly limits, and appends it to `token_record.md` |
| Global backup | scheduler + `backupctl` | At 12:00 every day, organizes the global configuration into `global_backup/<platform>/` (one per computer: mac, windows, and mac-2 or windows-2 for a second computer with the same system), committing and pushing only when something changed |
| Manual backup | `/assistant-speaker-for-c-backup` | `global` runs the global backup; project names back up those projects' CLAUDE.md, project-level skills and hooks into `project_backup/<platform>/`; several can be given at once. A project that does not use git is backed up as a whole folder |

### Architecture

```
assistant-speaker-for-c/
├── assistant-speaker-for-c-backup/  ← empty: your own backups land here when you run from this repo, and are never pushed to it
├── mac/                             ← the Mac app (Rust, SwiftUI), its one-step installer and packaging
├── windows/                         ← the Windows app (C#, WPF), its one-step installer and packaging
└── shared/                          ← used by both platforms
    ├── assistant_speaker_for_c/     ← all logic (hooks are thin wrappers around it)
    ├── hook-scripts/                ← hook entry points registered in the global settings.json
    ├── skills/                      ← skill sources, linked into ~/.claude/skills/
    ├── mod/                         ← the Claude Code plugin that connects each conversation to the app
    ├── assets/                      ← icons and the shared expression table
    ├── scripts/                     ← packaging steps both platforms use
    └── tests/
```

Runtime state (read-aloud switches, the chosen voice, the master switch, handoff notes, event log) lives in `~/.local/state/assistant-speaker-for-c/`, and the Microsoft speech key lives in `~/.config/assistant-speaker-for-c/azure.env`. Neither is in the repo. Backups go to a private `assistant-speaker-for-c-backup` repo in your own GitHub account, never into this public one: all your computers share it, and each computer's own settings are kept apart inside. When you run from this repo, the `assistant-speaker-for-c-backup/` folder is that repo on your computer, so you can open it to see what was backed up; with the installer it lives in the state folder. Handoff notes are kept for 90 days; to-do lists are never deleted automatically.

Projects that backups and usage statistics must not read can be listed in `~/.config/assistant-speaker-for-c/off-limits.txt`: one per line, either a project folder name or a full path; lines starting with `#` are comments.

### A Hook Must Never Block Claude

If a Claude Code hook exits with code 2, it blocks Claude from stopping or blocks the user's message. A broken global hook would jam every session in every project. So every hook swallows all exceptions at the top level and always exits 0, and each command in settings.json ends with `|| true` (on Windows without Git Bash, PowerShell runs it and it ends with `exit 0`); when a reply really must be sent back, that happens only through JSON on standard output. Errors go to `error.log` in the state folder so failures are not silent.

### How the Language Check Detects Simplified Chinese

"Did any character change after converting to Traditional?" does not work: the converter turns 台, which is normal in Taiwan, into 臺, and mis-converts 干擾 into 幹擾. Instead the check compares the share of characters that only appear in Simplified against those that only appear in Traditional, excluding characters common in Taiwan. The English share counts English words against Chinese characters rather than letters, so one long word does not flip the verdict. Requests that explicitly ask for English or Simplified Chinese pass, and each reply is sent back at most once to avoid loops.

Unattended runs (`claude -p`) and replies that are entirely JSON are not checked: a program reads those, and a rewrite would break it. To turn the check off for one project, set the environment variable `ASSISTANT_SPEAKER_FOR_C_LANGCHECK` to `off` there; to turn it off everywhere, say "/assistant-speaker-for-c off 語言檢查".

### Read Aloud Only Reads Three Fixed Sections

Replies often mix code, tables and progress notes, which are tedious to listen to. While read-aloud is on, the UserPromptSubmit hook asks Claude to put what should be spoken under three fixed headings ("what I did", "what I did not do", "what you need to do"), and the Stop hook reads only those. This is deliberate: Claude splits the reply as it writes, rather than a program guessing the important parts afterward.

Speech uses Microsoft's neural voices, with more than fifty to choose from: three Taiwanese voices, HsiaoYu (曉雨, female, default), HsiaoChen (曉臻, female) and YunJhe (雲哲, male), plus multilingual voices that speak Taiwanese Mandarin and can also read whole sentences in English, Japanese and other languages. Pick one from the menu in the control panel's "互動" tab, where "試聽" (Preview) reads the text in the "試聽內容" box with the voice shown in the menu (edit it freely, up to 5,000 characters; it is remembered, and leaving it empty reads the default sample), or use `/speak voice 雲哲`. The change applies to every session from the next time something is read. The reply is split into chunks that are synthesized and played as they arrive; leading and trailing silence on each chunk is forced to zero, otherwise nearly a second of silence appears between chunks. Without a key, or when a chunk fails, the rest is read by the built-in system voice, and nothing already read is repeated. Network failures, timeouts and server errors are retried up to twice first; a rejected key or an exceeded quota is not retried, and the reason is shown in the control panel's "互動" tab; a failed preview does not switch voices and shows the reason on the page instead.

You can edit the voice menu yourself: press "管理聲音" (Manage voices) in the "互動" tab. The first list is what is in the menu, where "刪除" removes a voice; the second is what can be added (queried from Microsoft for your region), where "加入" adds one. `/speak voice remove 雲哲` and `/speak voice add 雲哲` do the same. Microsoft voices are generated in the cloud, so there are no files on the computer to delete; removing a voice also clears any setting that refers to it.

The local voices (欣然, 安辰, 博文) are generated on the computer with [PrimeTTS](https://huggingface.co/Luigi/PrimeTTS): no key, no network, no character limit, Apache-2.0 licensed. Adding the first one downloads about 160 MB (about 200 MB installed) and needs `uv`; removing all three deletes the downloaded files. The list is stored in `voices.json` in the state folder.

Chinese names and groups for the voices are in `VOICES` in `shared/assistant_speaker_for_c/voices.py`; a new speech source is a module registered in `SOURCES`.

### Step Announcements Must Remember the List

When the task list moves on, the tool call does not carry the step name: the desktop app only says "next", and the terminal version only gives a number. So the hook remembers the latest list and the current position for each session to work out which name to say. Only the name is spoken, never progress details.

### The Master Switch and "New Features Start Off"

All hook-based features are switched from one file. New features always start off and take effect only when turned on; features that were already running before the switch existed (language check, handoff notes, read aloud) stay on by default so an update does not silently disable them. Read aloud has two levels: with the master switch on, each session still needs `/speak on`. On-demand skills have no switch; `/assistant-speaker-for-c` lists them separately.

### The Key File Guard: Finding Is Fine, Opening Is Not

While checking something, Claude often opens a `.env` file or a private key just to have a look, and the content ends up in the transcript. With this feature on, every action is checked before it runs:

- **Finding is fine**: listing names, checking whether a file exists and searching for mentions go straight through.
- **Opening is not**: opening, copying or changing a key file, or running a command that prints a login credential, is blocked without a prompt, so the work does not stop to wait for you. Claude looks for another way, skips a step it really cannot do, and tells you at the end.
- **Allow it for a while**: enter a time on the overview page of the app, or type `/auto-block-credential open 90` yourself (minutes; `2h` also works, 24 hours at most). It ends by itself. Meanwhile you are still asked every time, and subagents are always refused.
- **Only you can turn it off or allow access**: on the overview page of the app, or by typing `/auto-block-credential off`. Claude cannot run these switches or edit the settings file in a way that disables the guard; other settings can still be edited.

If you keep keys in a folder of your own under names the guard cannot recognize, list the folder in `~/.config/assistant-speaker-for-c/secret-folders.txt`, one per line, for example `~/my-keys`; lines starting with `#` are comments. The files inside can be listed but not opened. Claude can read this list but not change it.

The guard is on when its hook is in Claude Code's global settings file and off when it is not, so it costs nothing when unused. Blocked commands and file names are never written to a log.

It is meant for casual reading, and for trying another way after being blocked. **It does not guarantee that a key can never leak**:

- It only knows common file names and commands. A renamed file, or a program that reads the file itself and prints it, goes unseen.
- Another Claude Code started without your settings (for example with `--settings` or `--bare`) is not covered.
- A program that assembles the path of the settings file piece by piece is not caught.
- If you let Claude control the computer, it can press the switch in the app, and that looks the same as you pressing it.
- Listing the skipped steps at the end depends on Claude doing so.

### The Background Service Stays on This Machine, and Other Websites Cannot Drive It

The background service is a small server that listens only on the local machine (127.0.0.1) and starts at login. It serves only the app's control panel and the commands; there is no web page. It reads and writes the same state files as `/assistant-speaker-for-c` and `/speak`, so the control panel and the spoken commands always agree. Because it can flip switches and start backups, three things are deliberately blocked: it only accepts requests addressed to 127.0.0.1 or localhost, so a malicious site cannot point its own domain at this machine; requests from a browser are refused, and every request that changes something must also carry a specific header, which pages on other sites cannot send; and reading or changing data requires a token that only your account can read, so other accounts on the same computer can neither see nor change anything. The token is new every time the service starts. Only one account's service can run at a time; the app in the other account says that the port is taken. The control panel's layout follows "one-sentence verdict first, details after": the top line says whether everything is fine, and color is used only for status.

### How Token Usage Becomes "Percent of the Limit"

Anthropic does not publish how many tokens a plan limit equals; it only reports whole-number percentages for the entire account. The estimate therefore takes two steps, both plain arithmetic with no model calls:

1. **What this work used**: the usage in this conversation's transcript (subagents included) is summed and converted to US dollars at API prices as a common unit, because cache reads, cache writes and output are priced very differently. Other conversations running at the same time are not mixed in.
2. **Who the official percentage belongs to**: while a conversation is open, Claude Code reports the official percentages at the end of every turn and the mod writes them down (nothing extra is asked, so it costs nothing; "跟人物對話" (Talk to the character) must be on). Each increase is divided among the calls made during that period in proportion to their usage, so conversations add up to their project, and projects plus "別處" (elsewhere) add up to the official number.

Shares are shown as decimals, where 1 means the whole limit. Past rates are not used for this, because the same usage can take 20% more or less of the limit at different times; they only fill in periods without an official reading. Growth while nothing ran here counts as "elsewhere" (Claude chat, for example); chat used at the same time as Claude Code cannot be told apart. Limitations: the transcript format is not a public interface and may need fixes after a Claude Code update; some background calls are not written to the transcript, so tokens are slightly undercounted. After switching plans, run `tokenctl plan-changed` to recalibrate.

The official percentages cover the whole account, so with several computers, turn on "用量在幾台電腦之間同步" (Sync usage between computers) on each of them; otherwise what the others used is attributed to this one's conversations. It puts each conversation's title, project name and usage per 10 minutes in the private backup repo (`refs/usage/<computer id>`, not a branch, latest copy only), never the conversation itself. It checks once an hour and uploads only when there is new usage; after a failure it tries again the next hour, and since every upload holds the full last 31 days, one success fills every gap. Folders with the same name count as one project.

The control panel's Usage tab uses the same calculation, reads the files only when opened, and costs no tokens. Every project in the Codebase folder is included automatically, with conversations in subfolders and submodules counted under the same project; projects kept elsewhere are included once `/start-record-token` has been used there. Folders listed as off limits are not read. Without official readings, "Busiest 5 hours" simulates the official 5-hour windows (each starts at the first message and reopens after 5 hours).

Claude Code deletes old transcripts after about 30 days by default, so each finished week is saved as a small permanent summary (the "每週用量總結" switch, off by default).

### Why the Backup Is Organized Rather Than Copied

The point of the backup is that Claude on a new machine can read it and know how to restore it. So `global_backup/` has a fixed folder layout, and its README and `MANIFEST.json` state where each item came from, what it is for, and how to restore it; `backupctl restore` reads the same manifest.

- **Home paths become a placeholder**: the home directory path inside files becomes `{{HOME}}` and is replaced with the new machine's path on restore. Memory folders, originally named after the encoded full path, are renamed to the project name.
- **Secret scan**: every file is scanned before it is backed up, and one that looks like it holds a key or token is skipped. The scan matches common formats and cannot promise to recognize every one, so do not write keys into skills, memory or CLAUDE.md. Memory files and project backups are also scanned for machine-specific information (private IP addresses, personal email addresses and so on) and skipped if found. Files skipped by the global backup are listed in `SKIPPED.md` and announced with a system notification; those skipped by a project backup are listed in that project backup's README.
- **Commit only on change**: the backup is rebuilt every time but committed only when the content actually changed, and only the backup folder is committed, never other work in progress.
- **One copy per machine**: `mac/` and `windows/` live side by side in the same repo, a second computer with the same system automatically gets `mac-2/` or `windows-2/`, and each machine rebuilds and commits only its own folder. Backups are built in a dedicated clone in the state folder that tracks the remote main and pushes straight to it, so none of your working folders are ever touched; if the other machine pushed first, the backup is replayed on top and pushed again. A backup from another computer with the same system can be restored; one from a different system can only be previewed (`restore --from`), because paths and hook commands differ.
- **Only to a private repo**: you choose where backups go. Nothing is backed up until you do, and it never falls back to the program's own repo. Every push first checks that the destination is still private and stops if it is public or cannot be checked.
- **Deliberately not backed up**: conversation transcripts (too large and too private), caches, `~/.claude.json` (may contain tokens), and the keys you enter (Microsoft speech, Claude API, Hugging Face).
- **Projects without git are backed up whole**: their files exist on this computer only, so the whole folder goes up. It lives at `refs/files/<platform>/<project>` in the same repo, not on a branch, so cloning the repo does not pull gigabytes. Only changed files are sent, in batches, and an interrupted upload picks up where it stopped. Anything that can be reinstalled (node_modules, .venv and so on), files that look like they hold keys, and files over 90 MB are left out; one project can be at most 5 GB.
- **What is missing is written down too**: once a computer breaks there is no way to look up what it had, so the global backup also writes `REDO.json`: the projects and where to clone them from, where key files were, which MCP connections and plugins were set up. Names only, never contents. Restoring lists what this computer still lacks, and so does `backupctl redo`.

### File Layout

| Path | Contents |
|---|---|
| `shared/hook-scripts/stop_hook.py` | Language check, handoff notes, read aloud |
| `shared/hook-scripts/prompt_hook.py` | Reminds Claude to use the three fixed headings while read-aloud is on |
| `shared/hook-scripts/step_hook.py` | Step announcements |
| `shared/hook-scripts/credential_hook.py`, `shared/assistant_speaker_for_c/credential_*.py`, `credentialctl.py` | Key file guard: the rules, taking bash and PowerShell commands apart, the switch |
| `shared/assistant_speaker_for_c/langcheck.py` | English share and Simplified Chinese detection |
| `shared/assistant_speaker_for_c/speech.py`, `azure_tts.py` | Playback control and Microsoft speech |
| `shared/assistant_speaker_for_c/voices.py` | Available voices, the chosen voice, and the last voice used by each character |
| `shared/assistant_speaker_for_c/sections.py` | Definition and extraction of the three fixed sections |
| `shared/assistant_speaker_for_c/handoff.py` | Handoff notes and the to-do list |
| `shared/assistant_speaker_for_c/features.py`, `consolectl.py` | Master switch and the `/assistant-speaker-for-c` console |
| `shared/assistant_speaker_for_c/steps.py` | Task-list step tracking |
| `shared/assistant_speaker_for_c/backup.py` | Global backup, project backup, restore, daily schedule |
| `shared/assistant_speaker_for_c/install.py` | Installer: skill links, merging hooks into settings.json |
| `shared/assistant_speaker_for_c/winsched.py` | Windows Task Scheduler (daily backup, background service) |
| `shared/assistant_speaker_for_c/dashboard.py` | Background service: data and actions for the control panel, plus scheduled clean-up |
| `shared/assistant_speaker_for_c/skills.py` | Listing global skills and building install packages |
| `shared/assistant_speaker_for_c/avatar.py` | Connection to the desktop character app |
| `shared/assistant_speaker_for_c/modeling/` | Character making: prompts, picture checks, cutting, repairing, rigging, personality |
| `shared/assistant_speaker_for_c/github.py`, `full_restore.py` | GitHub sign-in and backup location; restoring everything from a backup |
| `shared/assistant_speaker_for_c/project_files.py`, `project_restore.py`, `redo.py` | Backing up projects without git as a whole; putting a project backup back into its folder; the list of what has to be redone by hand on a new computer |
| `shared/assistant_speaker_for_c/modeling/merge.py` | When two computers share a character backup, decides file by file which side changed: a newer backup is never overwritten, and the user picks when both changed |
| `shared/assistant_speaker_for_c/category_sync.py` | Keeps skill categories in sync between the user's computers: decides skill by skill which side changed, and the user picks when both moved the same one |
| `mac/`, `windows/` | The app: desktop character, control panel and first-time setup; see [shared/README.md](shared/README.md) |
| `mac/scripts/`, `windows/scripts/`, `shared/scripts/` | Build the Mac and Windows installers and collect third-party licenses |
| `shared/assistant_speaker_for_c/claude_code.py`, `updates.py` | Checks when the app opens: is Claude Code usable, is there a newer version |
| `shared/skills/` | The eight skills: `speak`, `handoff`, `assistant-speaker-for-c`, `assistant-speaker-for-c-backup`, `work-journal`, `start-record-token`, `stop-record-token`, `auto-block-credential`. All but `assistant-speaker-for-c` and `speak` are linked or unlinked with their switch |

### Known Limitations

- Supports macOS and Windows 10/11. Linux is untested.
- After moving the repo, run the installer again: the hook commands in settings.json point to where the repo was at install time.
- Choose the projects folder on the control panel's settings page; until then it is guessed as the repo's parent, or `~/Codebase` when installed from an installer.
- Steps are announced only when Claude keeps a task list: the desktop app's task list, or TaskCreate and TaskUpdate (TodoWrite in older versions) in the terminal version. With newer models the terminal version does not offer these tools by default, so nothing is announced; to use them, set the environment variable `CLAUDE_CODE_ENABLE_TODO_TOOLS` to `1` before starting Claude Code ([official documentation](https://code.claude.com/docs/en/tools-reference#task-tool-availability)).
- On Windows without Git for Windows, skills such as `/assistant-speaker-for-c` and `/speak` and the backups do not work; read-aloud, the language check and handoff notes still do, and you choose which conversations are read aloud on the control panel's 「互動」 page.
- Microsoft speech runs on the free tier with a monthly character limit; beyond it, the built-in voice is used. If the computer has no Chinese system voice, the built-in voice cannot read Chinese, and the control panel's 「互動」 page says so.
- When making a character, cutting pictures uses a free Hugging Face service with a usage limit; the picture is sent to that site.
- The machine-information scan is pattern based and can misfire: a memory file that merely mentions a public email address is skipped too.
- Scheduled-task timetables live inside the Claude desktop app; the backup holds only the task contents, so schedules must be recreated in the app after restoring.
- Two user accounts on one computer cannot use it at the same time: the background service uses a fixed port, so the account that starts later sees an explanation and cannot connect to the other one's.
- A computer is recognised in the backup by a random code. If you copy everything to a new computer (for example with Migration Assistant), both share one place in the backup, so stop backing up from the old one.
- The background service and the app keep out other accounts and outside websites. Programs running under your own account can already do whatever you can, so they are not kept out.

---

# Setup Guide

## Part A. Install the Tools

### 1. Install Homebrew, uv and gh

Homebrew is the macOS package manager; uv installs the Python version and packages this project needs; gh is GitHub's command-line tool, used to sign in to GitHub and push backups.

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

```bash
brew install uv gh
```

### 2. Sign in to GitHub

```bash
gh auth login
```

Choose GitHub.com and HTTPS, and agree to authenticate git with your GitHub credentials.

### 3. Install and sign in to Claude Code

Follow the official instructions: https://code.claude.com/docs/en/setup . Open Claude Code once to sign in; this creates the `~/.claude/` folder.

## Part B-0. Install from the Installer

If you only want to use it, [the installer](https://github.com/beethoreven/assistant-speaker-for-c/releases/latest) is enough: no clone, no separate uv or Python (you still need Claude Code from Part A; you sign in to GitHub in the setup window).

To check that a download was not tampered with, compute its SHA-256 and compare it with the `sha256:` next to the file name on the [download page](https://github.com/beethoreven/assistant-speaker-for-c/releases/latest). Files cannot be replaced once released.

```bash
shasum -a 256 ~/Downloads/assistant-speaker-for-c-*.dmg
```

```powershell
Get-FileHash "$HOME\Downloads\assistant-speaker-for-c-*.exe"
```

On Windows, install [Git for Windows](https://git-scm.com/downloads/win) first. Without it, read-aloud, the language check and handoff notes still work, but skills such as `/assistant-speaker-for-c` and `/speak` run bash scripts and backups need Git, so those only work once it is installed. Without `/speak`, choose which conversations are read aloud under 「哪些對話要念出來」 on the control panel's 「互動」 page.

### Mac

1. Open `assistant-speaker-for-c-<version>-mac-<arch>.dmg` and drag the app to Applications.
2. Open 「語音助教」 from Applications. The image is not notarized by Apple, so a downloaded copy is blocked at first: choose Open Anyway in System Settings → Privacy & Security.
3. Click 「開始設定」 in the setup window. If Claude Code is missing or not signed in, the app stays locked and explains what to do; click 「再檢查一次」 afterwards. Claude chat alone, without Claude Code, is not enough.
4. Choose where backups go: click 「用 GitHub 登入」 and enter the code shown on screen in your browser. This sign-in can read and write every repo in your account; 語音助教 only uses it to store backups. The first time, a private `assistant-speaker-for-c-backup` repo is created in your account and holds every backup; an existing backup is reused. You can skip this and choose later under 「備份位置」 on the settings page.
5. If you have a backup, click 「從備份拿回來」. It first lists what will be added or changed, points out settings that will run by themselves, change where things connect or allow more, and can show every changed line; then it brings back characters, settings, records, your own skills, the global CLAUDE.md and Claude's memory. Files that already exist with different content are only replaced if you tick them. The Microsoft speech, Claude API and Hugging Face keys are not backed up, so enter them again if this computer does not have them; files that look like they hold a key are not backed up either.
6. On a first install, choose which other features to turn on, then make your own character on the 「建模」 page.

To update, replace the app with the one from a newer image and open it once. To remove it, use 「移除語音助教…」 at the bottom of the settings page. The keys you entered stay; delete `~/.config/assistant-speaker-for-c` if you do not want them.

If you signed in with GitHub, that sign-in stays on the computer after removal. To cancel it, revoke "GitHub CLI" under "Authorized OAuth Apps" at https://github.com/settings/applications ; other computers signed in with it may have to sign in again.

### Windows (10 1809 or later, 64-bit)

1. Open `assistant-speaker-for-c-<version>-windows-x64.exe` from File Explorer, not from Claude's window or terminal (some antivirus products misbehave there). The installer is not signed; if "Windows protected your PC" appears, choose More info → Run anyway.
2. Choose where to install and click 「安裝」. No administrator rights are needed. The default is `%USERPROFILE%\.local\share\assistant-speaker-for-c`; another drive is fine, but avoid `AppData`, because some antivirus products block programs that run from there.
3. The app opens when the installer finishes. Click 「開始設定」 in the setup window.
4. If you have a backup, click 「從備份拿回來」.

To update, run a newer installer; it installs to the same place. To remove it, choose 「語音助教」 in Settings → Apps and uninstall. Characters, settings, records and the keys you entered stay, so a later install picks them up again; to drop the keys, delete `%USERPROFILE%\.config\assistant-speaker-for-c`. The GitHub sign-in stays too; cancel it the same way as on Mac, above.

### Build the installer yourself

The output goes to `mac/dist/` or `windows/dist/`. See [shared/README.md](shared/README.md) for the tools and versions; Windows also needs [Inno Setup 7](https://jrsoftware.org/isdl.php), runs in Git Bash, and needs the repo at a path of at most 40 characters.

```bash
./mac/scripts/package-mac.sh
```

```bash
./windows/scripts/package-windows.sh
```

## Part B. Get the Code and Install

### 1. Clone

Any location works; run the installer again after moving it.

```bash
mkdir -p ~/Codebase && git clone https://github.com/beethoreven/assistant-speaker-for-c.git ~/Codebase/assistant-speaker-for-c
```

### 2. Run the installer

```bash
~/Codebase/assistant-speaker-for-c/mac/install.sh
```

It installs Python 3.14 and the packages (uv downloads the right version from `shared/.python-version`), links `shared/skills/` into `~/.claude/skills/`, adds the hooks to `~/.claude/settings.json` (backing up the original as `settings.json.bak-assistant-speaker-for-c-<time>`), and installs the daily backup schedule and the background service that starts at login. It is safe to run again; nothing is added twice.

### 3. Add the Microsoft speech key (only for neural voices)

1. Open the Speech resources in the Azure portal: https://portal.azure.com/#browse/Microsoft.CognitiveServices%2Faccounts
2. Open your Speech resource, choose "Keys and Endpoint" on the left, and copy "KEY 1" and "Location/Region".
3. Create the key file, readable only by you:

```bash
mkdir -p ~/.config/assistant-speaker-for-c && touch ~/.config/assistant-speaker-for-c/azure.env && chmod 600 ~/.config/assistant-speaker-for-c/azure.env && open -e ~/.config/assistant-speaker-for-c/azure.env
```

4. Write these two lines in the opened file and save:

```
AZURE_SPEECH_KEY=<KEY 1>
AZURE_SPEECH_REGION=<region, e.g. eastasia>
```

Without a key everything still works; read-aloud uses the macOS built-in voice.

### 4. Desktop character (optional)

Use an installer, or build it as described in [shared/README.md](shared/README.md). With an installer, 「先不要」 in the setup window keeps using this checkout; 「開始設定」 switches to the program that comes with the installer.

## Part B-W. Windows: Get the Code and Install

Run these in PowerShell. The examples use `D:\`; use whichever drive holds your projects. **Do not put it under `AppData\Local`**: some antivirus products sandbox freshly created executables there, which can even crash the machine.

1. Install Git for Windows (https://git-scm.com/downloads/win ) and the GitHub CLI (https://cli.github.com/ ), then sign in to GitHub:

```powershell
gh auth login
```

2. Set where uv keeps its cache and Python (once; new windows pick it up):

```powershell
foreach ($k in @{UV_CACHE_DIR='D:\DevTools\uv-cache'; UV_PYTHON_INSTALL_DIR='D:\DevTools\uv-python'; UV_PYTHON_BIN_DIR='D:\DevTools\uv-python\bin'; UV_TOOL_DIR='D:\DevTools\uv-tools'; UV_TOOL_BIN_DIR='D:\DevTools\uv-tools\bin'}.GetEnumerator()) { [Environment]::SetEnvironmentVariable($k.Key, $k.Value, 'User') }
```

3. Install uv on the same drive (the installer adds it to PATH):

```powershell
$env:UV_INSTALL_DIR='D:\DevTools\uv'; irm https://astral.sh/uv/install.ps1 | iex
```

4. Close PowerShell, open a new one, then clone and run the installer:

```powershell
git clone https://github.com/beethoreven/assistant-speaker-for-c.git D:\Codebase\assistant-speaker-for-c
```

```powershell
powershell -ExecutionPolicy Bypass -File D:\Codebase\assistant-speaker-for-c\windows\install.ps1
```

It installs Python 3.14 and the packages, links `shared/skills/` into `~/.claude/skills/` with directory junctions, adds the hooks to `~/.claude/settings.json` (backing up the original), and creates the daily backup and the at-logon background service in Task Scheduler. It is safe to run again.

5. Microsoft speech key (only for neural voices): get the key and region as in Part B step 3 and save them to `%USERPROFILE%\.config\assistant-speaker-for-c\azure.env` with the same two lines. Without a key, read-aloud uses the built-in Windows voice.

6. Desktop character (optional): install it with the installer, see Part B-0. In the setup window, 「先不要」 keeps using this checkout; 「開始設定」 switches to the program that comes with the installer.

## Part C. Restore the Old Machine's Global Configuration

Backups are kept per machine: `global_backup/mac/` and `global_backup/windows/`, with `mac-2/` or `windows-2/` for a second computer with the same system. These commands use this computer's own backup, or the most recent one from the same system if this computer has none yet (on Windows, run them in Git Bash with `D:/Codebase/assistant-speaker-for-c/...`). Add `--from windows-2` to choose one; a different system's backup is preview only, so pick the items you need by hand. In the app, 「從備份拿回來」 asks which computer to use when there is more than one.

On a machine where no backup location has been chosen, sign in to `gh` and run this once. It reuses the backup already in your account, or creates a private `assistant-speaker-for-c-backup`, and turns on 「備份」 (Backup):

```bash
~/Codebase/assistant-speaker-for-c/shared/skills/assistant-speaker-for-c/backupctl place
```

1. Preview what would be written (changes nothing):

```bash
~/Codebase/assistant-speaker-for-c/shared/skills/assistant-speaker-for-c/backupctl restore
```

2. When it looks right, restore for real. Existing files are first saved as `.bak-<time>`:

```bash
~/Codebase/assistant-speaker-for-c/shared/skills/assistant-speaker-for-c/backupctl restore --apply
```

3. Run the installer again so the hooks are present (the restored settings.json may have replaced the ones just added):

```bash
~/Codebase/assistant-speaker-for-c/mac/install.sh
```

On Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File D:\Codebase\assistant-speaker-for-c\windows\install.ps1
```

4. Items not in the backup must be handled by hand; the list is in the 「沒有備份、要重新設定的東西」 section of `global_backup/<platform>/README.md`.

## Part D. Verify the Installation

1. Restart Claude Code.
2. Run the tests (on Windows, run `uv run pytest` in the repo's `shared` folder):

```bash
cd ~/Codebase/assistant-speaker-for-c/shared && uv run pytest
```

3. Type `/assistant-speaker-for-c` in Claude Code; it should list every feature and its switch. If the app is installed, type `/assistant-speaker-for-c dashboard`; the control panel should open.
4. Type `/speak on`, then ask anything; the reply should be read aloud.
5. For the daily global backup at noon: sign in to `gh` (`gh auth login`), then choose where backups go (on Windows, run it in Git Bash with `D:/Codebase/assistant-speaker-for-c/...`):

```bash
~/Codebase/assistant-speaker-for-c/shared/skills/assistant-speaker-for-c/backupctl place
```

This turns on 「備份」 (Backup), and also 「全域備份」 (Global backup) when the backup repo was created just now. If it reused an existing backup, say "/assistant-speaker-for-c on 全域備份" in Claude Code.

## Part E. Environment Variables

None are required; defaults apply when unset.

| Variable | Required | Description |
|---|---|---|
| `ASSISTANT_SPEAKER_FOR_C_LANGCHECK` | No | Set to `off` in a project to disable the language check; `no-simplified` disables only the Simplified Chinese check |
| `ASSISTANT_SPEAKER_FOR_C_TTS` | No | Set to `say` to force the built-in system voice |
| `ASSISTANT_SPEAKER_FOR_C_AZURE_VOICE` | No | Name of a Microsoft voice, which may be one outside the list; it overrides the menu in sessions where it is set, and the control panel cannot see it |
| `ASSISTANT_SPEAKER_FOR_C_VOICE` | No | Built-in voice name: Meijia on Mac; on Windows, the first Taiwanese Chinese SAPI voice |
| `ASSISTANT_SPEAKER_FOR_C_CODEBASE` | No | Folder holding all projects; overrides the one chosen on the settings page |
| `XDG_STATE_HOME` | No | Parent of the state folder, default `~/.local/state` |
| `XDG_CONFIG_HOME` | No | Parent of the key file folder, default `~/.config` |
