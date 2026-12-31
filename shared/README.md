# 桌面人物 App：兩個平台共同的說明

語音助教的桌面人物：一個浮在其他視窗上面的 2D 角色，會把 Claude 的回覆說出來、對嘴、換表情，下面同步顯示字幕；也可以直接在旁邊對 Claude 說話、回答它的問題。沒在說話時安靜地待在旁邊，不會搶走打字的焦點。

支援 macOS（Intel 與 Apple 晶片，14.0 以上）和 Windows（10 1809 以上，64 位元）。兩個平台功能相同：Mac 版用 Rust 與 SwiftUI，Windows 版用 C# 與 WPF。

## 組成

位置都從 repo 最上層算起。

| 位置 | 內容 |
|---|---|
| `mac/src/face.rs` | 表情與角色個性：共用的表情表加上每個角色自己的設定 |
| `mac/src/mood.rs` | 依說話、工作狀態、閒置時間決定現在的表情 |
| `mac/src/lips.rs` | 從聲音的音量算出嘴巴張開多少 |
| `mac/src/store.rs` | 角色列表與 App 設定 |
| `mac/src/control.rs`、`mac/src/protocol.rs` | 讓其他程式連進來的通道與指令格式 |
| `mac/src/chat.rs` | 連著的對話、等使用者回答的問題 |
| `mac/src/library.rs` | 這台電腦上已經有的對話，讀 Claude 桌面版的清單 |
| `mac/src/link.rs` | 由 Claude Code 啟動的兩種用法：把話帶進對話（`--bridge`）、等使用者回答（`--ask`） |
| `shared/mod/` | Claude Code 的外掛（mod），把每個對話接到 App |
| `mac/ui/` | Mac 的原生介面（SwiftUI）：角落按鈕、字幕、對話框、控制台 |
| `mac/src/engine.rs` | 角色引擎 [p2l-runtime](https://github.com/tsunehimatoi/p2l-runtime) 的包裝 |
| `mac/src/mac/` | Mac 專屬：視窗、選單列、Metal 畫圖、播放聲音 |
| `shared/assets/expressions.json` | 共用的表情表，兩個平台讀同一份 |
| `windows/app/core/` | Windows 版的規則：跟 `mac/src/` 同名的檔案一對一（表情、情緒、嘴型、對話、指令格式） |
| `windows/app/ui/` | Windows 版的介面（WPF），跟 `mac/ui/` 同名的檔案一對一 |
| `windows/app/win/` | Windows 專屬：人物視窗、畫圖、播放聲音、named pipe、通知區圖示 |
| `windows/tests/` | Windows 版的測試 |

`shared/mod/`、`shared/assets/` 兩個平台共用。Mac 版專屬的是 `mac/src/mac/` 與 `mac/ui/`；`mac/src/` 其他檔案的規則改了，`windows/app/core/` 要跟著改。

安裝檔與安裝步驟見[最上層的 README](../README.md)。

## 使用

從「應用程式」資料夾（Windows 是開始功能表）點開「語音助教」，人物會出現在螢幕右下角，可以拖到別的位置。右上角的光球打開控制台，左上角的對話鈕用來跟 Claude 說話：先選分類（釘選、各專案、未分類），再選開新對話或既有的對話。對方在忙的時候，說的話會先排隊（存在狀態資料夾的 `desktop-queue.json`），確定送到才拿掉；中途斷線的話，接回來會自己再送。App 重開之後不會自己送：上次沒送完的留在原本的對話裡，由你選「再送一次」或「不送了」。

對話都在 Claude 桌面版裡，所以要裝桌面版：

- **開新對話**：App 打開 Claude 的新對話，資料夾和第一句話都填好，在那裡確認資料夾、按 Enter 才會送出。連結只能填好輸入框，不能替你按。這一句不會排隊，人物旁邊也不會留著。10 分鐘內送出的話，App 會認出這個對話，後面的話就能從人物旁邊直接送；更晚才送出的，從清單上選那個對話。太長、放不進連結的話會改放剪貼簿，貼上就好。
- **休息中的對話**：App 在 Claude 打開它，醒了就會接上，排著的話自己送過去。等了 10 分鐘還沒接上就先停著，由你選「再送一次」或「不送了」，不會放了很久才突然送出去。Claude 同時開著太多對話時，只打開不會醒，在那個對話的輸入框打一個字就會。
- 對話封存或刪掉時，還沒送到的話列在選分類的那一頁，可以複製到別的對話，或選「不送了」。你自己在 Claude 說了排著的同一句，App 就不會再送一次。

其他選項在選單列（Windows 是通知區）的圖示裡：永遠在最上面、顯示人物、角色、登入時自動打開、結束。

控制台的資料來自背景服務（`127.0.0.1:47331`），「設定」頁可以換風格：四個範本，加上主色、副色、背景、卡片、文字五個可以自己調的顏色，其餘的顏色都從這五個算出來。配色與版面參考 [Horizon UI](https://github.com/horizon-ui/horizon-tailwind-react) 與 [shadcn-admin](https://github.com/satnaing/shadcn-admin)（都是 MIT 授權）。

## 角色

角色放在狀態資料夾（`$XDG_STATE_HOME/assistant-speaker-for-c`，預設 `~/.local/state/assistant-speaker-for-c`）的 `avatars/<代號>/`：

- `character.p2lrt`：角色檔，用 [PSD2Live](https://github.com/tsunehimatoi/psd2live) 從分層 PSD 產生。
- `profile.json`：角色個性，可以省略。

```json
{
  "name": "顯示的名字",
  "front_only": true,
  "style": { "smile": 1, "energy": 1, "eyes": 1, "mouth": 0 },
  "limits": { "ParamMouthForm": [-1, -0.22] },
  "replace": { "微笑": "認可" },
  "expressions": { "認可": { "ParamBrowLY": 0.3 } }
}
```

`front_only` 固定正面；`style` 是個性的四個數字：笑的程度（0 是不會笑）、表情的幅度、眼睛張開的程度、嘴角的位置；`limits` 限制參數範圍，套用在每一種表情上；`replace` 把不做的表情換成別的；`expressions` 是這個角色自己的表情。

## 指令格式

Mac 連到狀態資料夾裡的 `desktop.sock`，一行一個 JSON，每個指令回覆一行。Windows 用 named pipe（message 模式，一則一個 JSON），名稱是 `assistant-speaker-for-c-desktop-` 加上狀態資料夾完整路徑（轉小寫）的 SHA-256 前 16 個字。

| 指令 | 作用 |
|---|---|
| `{"cmd":"play","path":"…","face":"認可","text":"…"}` | 播一段聲音並對嘴、同步顯示字幕，播完才回覆；連線中斷就停止播放 |
| `{"cmd":"caption","text":"…"}` | 不出聲，只用字幕顯示 |
| `{"cmd":"stop"}` | 停止說話，回到平常的表情 |
| `{"cmd":"work","session":"…","state":"thinking","prompt":"…"}` | 工作狀態：`thinking`、`done`、`asking`。回覆裡的 `from_app` 代表這一輪是在 App 裡問的 |
| `{"cmd":"avatar","id":"…"}` | 換角色 |
| `{"cmd":"show","visible":true}`、`{"cmd":"on_top","on_top":true}` | 顯示、永遠在最上面 |
| `{"cmd":"reload"}` | 重新讀角色資料夾 |
| `{"cmd":"restored","login":true}` | 設定檔從備份拿回來了：重新讀 `desktop.json` 與 `look.json`，並開關「登入時自動打開」 |
| `{"cmd":"open","window":"dashboard"}` | 打開控制台（`dashboard`）、它的某一頁（`overview`、`skills`、`usage`、`interaction`、`modeling`、`settings`），或對話框（`chat`） |
| `{"cmd":"import","files":["…"]}` | 匯入角色檔案（.asfcm），只有 Windows 有：在檔案總管點兩下時，由新開的那支交給執行中的 App |
| `{"cmd":"quit"}` | 結束 App |
| `{"cmd":"status"}` | 目前狀態與每個角色會做的表情 |

`session` 與 `ask` 只接受同一支程式的連線。沒有任何指令能替使用者說話或回答：這兩件事只會從視窗上的操作送出去。這個檢查防的是別的帳號和意外的連線，擋不住同一個帳號底下的程式。

## 接上 Claude Code

- 把 App 裡的 `Contents/Resources/mod`（Windows 是安裝資料夾的 `mod`）連結到 `~/.claude/skills/assistant-speaker-for-c-desktop`，新開的對話就會自動接上。
- 在 `~/.claude/settings.json` 的 `PermissionRequest` hook 執行 `assistant-speaker-for-c-desktop --ask`，Claude 的問題和權限詢問就會同時出現在人物旁邊。內容放不下時，要捲到最底才能按「允許這一次」；一大段空白會寫成「〔這裡空了 N 行〕」，不會把後面的內容擠到看不見的地方。App 沒開、人物隱藏、按了「收起來」或沒有回答時，照舊由 Claude 自己的視窗詢問。沒有人在看的自動執行（`CLAUDE_CODE_SESSION_ATTENDED` 是 0）不問。

在 Claude Code 2.1.353 測試過。

## 建置

### Mac

需要 Rust 1.100 以上與 Xcode 26 以上，指令都在 `mac/` 執行。

```bash
cargo test
claude plugin test ../shared/mod
./scripts/bundle-mac.sh
```

打包好的 App 在 `mac/dist/`，檔名帶版本號。安裝到「應用程式」資料夾，名稱固定為 `語音助教.app`：

```bash
./scripts/install-mac.sh
```

實際啟動檢查一輪（靜音，用獨立的狀態資料夾，裡面要先放好至少一個角色）：

```bash
python3 scripts/live-check.py target/release/assistant-speaker-for-c-desktop <狀態資料夾的上層> <聲音檔>
```

### Windows

需要 [.NET SDK](https://dotnet.microsoft.com/download/dotnet/11.0) 11.0 以上與 Git for Windows，以下在 Git Bash 執行，都從 `windows/` 開始。`dotnet` 不在 PATH 時，設 `DOTNET_ROOT` 指到放 .NET SDK 的資料夾。

```bash
./scripts/bundle-windows.sh
```

會下載人物引擎（核對過雜湊），打包成 `windows/dist/app/`，裡面附了執行要用的 .NET。安裝檔由 `windows/scripts/package-windows.sh` 做。引擎下載好之後才跑得到全部的測試：

```bash
cd tests && dotnet test
```

看每一頁的外觀（只有偵錯版有，不會打開視窗）：

```bash
cd app && dotnet run -- --screenshots <輸出的資料夾> <風格：soft、night、plain 或 energy>
```

## 相依套件的版本

p2l-runtime 沒有發布到 crates.io，所以固定在 v1.7.0 的提交；Windows 用官方發布的同一版 DLL。角色檔的格式可能隨版本改變，升級時要連角色檔一起重新測試。
