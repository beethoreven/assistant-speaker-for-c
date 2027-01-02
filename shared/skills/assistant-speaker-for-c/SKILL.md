---
name: assistant-speaker-for-c
description: assistant-speaker-for-c 外掛的控制台與總開關：列出所有外掛功能（開關狀態、做什麼、檔案在哪、上次執行時間），開或關單一功能，或全部關掉／打開；也負責查備份狀況與在新電腦還原設定（手動備份用 /assistant-speaker-for-c-backup）。使用者輸入 /assistant-speaker-for-c（可帶 list、on、off、all-off、all-on），或說「列出外掛」「有哪些外掛功能」「把某某功能關掉／打開」「外掛全部關掉」「全部打開」「備份狀況」「還原設定」「還原專案」「還缺什麼要自己重做」「打開儀表板」時使用。
---

# assistant-speaker-for-c 控制台

所有外掛功能的開關集中在一個開關檔，由這個 skill 資料夾裡的 `consolectl` 讀寫。用 Bash 執行，帶一個參數：

| 使用者的意思 | 參數 |
|---|---|
| `/assistant-speaker-for-c`、「列出外掛」「有哪些功能」「現在開了哪些」 | `list` |
| 「把語言檢查關掉」「打開念步驟名稱」 | `off <功能>`／`on <功能>`，功能用中文名稱或 key 都可以 |
| 「外掛全部關掉」 | `all-off` |
| 「外掛全部打開」 | `all-on` |
| 「打開儀表板」「打開控制台」 | `dashboard`（開 App 的控制台；還沒裝 App 的話，會說明去哪裡下載） |

規則：

- `list` 的結果照原樣用條列整理給使用者，不要省略「上次執行」。
- 開關改完回報一句結果即可。使用者講的功能名稱對不到時，先 `list` 再問是哪一個。
- 有些開關連著 skill，例如關掉「交接紀錄」，`/handoff` 和 `/work-journal` 會一起拿掉，打開再放回來。要重新開一個對話才看得到變化。
- 打開「備份」之前要先在 App 的「設定」頁登入 GitHub，選好備份位置。沒有用 App 的，請使用者登入 `gh`，再執行 `backupctl place`：選好會自動打開「備份」，新建備份 repo 的話「全域備份」也一起打開。
- 「念步驟名稱」在「朗讀」底下：朗讀關著時它鎖定為關，要先打開朗讀。使用者只叫你開念步驟名稱時，告訴他要先開朗讀，不要自己順手打開。
- 新功能一律預設關閉；朗讀的總開關打開後，仍要各 session 用 `/speak on` 才會念。

- 「金鑰檔防護」可以打開，不能由你關掉，「全部關掉」也不會關到它：請使用者自己在 App 的總覽頁按，或輸入 `/auto-block-credential off`。不要換別的方法關。

## 備份與還原

手動備份交給 `/assistant-speaker-for-c-backup`（global 或專案名稱，可以一次帶多個）。這個 skill 只處理：

| 使用者的意思 | 指令 |
|---|---|
| 「上次備份的結果」「備份狀況」 | `backupctl status` |
| 「在新電腦還原設定」 | 先 `backupctl restore` 預覽並把清單給使用者看，同意後才 `backupctl restore --apply` |
| 「把某個專案拿回來」「還原專案」 | 先 `backupctl project-restore <專案名稱>` 預覽，同意後加 `--apply`。有用 git 的專案要先 `git clone` 下載回來；沒有用 git 的會整個拿回來，可能要下載很久，用背景執行 |
| 「還缺什麼」「換電腦之後還有什麼要自己弄」 | `backupctl redo`，照輸出逐項告訴使用者怎麼重做 |

新電腦還原的完整說明在備份裡的 `global_backup/<平台>/README.md`（每台電腦各一個資料夾：`mac/`、`windows/`，同一種系統的第二台是 `mac-2/`、`windows-2/`，各有自己的 README）。預設用這台自己的備份，這台還沒備份過就用同一種系統裡最近更新的，第一行會印出用了哪一份。要用別的用 `backupctl restore --from windows-2` 指定；不同系統的只能預覽。
