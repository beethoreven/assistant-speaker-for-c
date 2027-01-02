---
name: assistant-speaker-for-c-backup
description: 手動備份：/assistant-speaker-for-c-backup global 備份全域設定；/assistant-speaker-for-c-backup 專案名稱… 備份一個或多個專案的 CLAUDE.md、專案層級 skill 和 hook（沒有用 git 的專案，整個資料夾都備份），可以混著一次帶，例如 /assistant-speaker-for-c-backup global my-project other-project。使用者輸入 /assistant-speaker-for-c-backup，或說「現在備份全域設定」「備份這個專案」「把某某專案備份起來」時使用。
---

# 手動備份

用 Bash 執行這個 skill 資料夾裡的 `backupctl manual`，把使用者給的參數原樣接在後面：

| 使用者的意思 | 指令 |
|---|---|
| `/assistant-speaker-for-c-backup global`、「現在備份全域設定」 | `backupctl manual global` |
| `/assistant-speaker-for-c-backup my-project other-project` | `backupctl manual my-project other-project` |
| `/assistant-speaker-for-c-backup global my-project` | `backupctl manual global my-project` |
| 「備份這個專案」（沒說名稱） | 用目前專案資料夾的名稱，例如 `backupctl manual my-project` |
| `/assistant-speaker-for-c-backup`（沒帶參數） | 不要猜，問使用者要備份 global 還是哪些專案 |

- 專案名稱用專案資料夾底下的資料夾全名。專案資料夾是第一次設定時選的（之後可以在 App 的「設定」頁換），沒選過就是 `~/Codebase`（從原始碼執行的，是程式資料夾的上一層）；名稱對不到時，`backupctl` 會印出它找的完整位置。使用者講縮寫或對不到時，先問清楚，不要自己猜。
- 全域備份放在備份（位置看 App「設定」頁的「備份位置」）的 `global_backup/<平台>/`，專案備份放在 `project_backup/<平台>/<專案名稱>/`（平台是 mac 或 windows，同一種系統的第二台是 mac-2、windows-2；每台各自存、互不覆蓋），有變更才提交並推上 GitHub。
- 沒有用 git 的專案，整個資料夾的檔案也會備份（node_modules、.venv 這類可以重新安裝的、疑似金鑰的、超過 90 MB 的除外）。第一次可能有好幾 GB，要傳很久：用背景執行，做完再回報。中斷了再執行一次，會從還沒傳的接著做。
- 手動備份不受總開關影響；總開關只管每天中午的自動備份。
- 執行完照輸出逐項回報：成功、沒有變更、找不到專案、推送失敗。有檔案沒有備份時，只說輸出裡寫出來的那幾個（上次沒說過的）；跟上次一樣的一句話帶過，不要自己去把整份清單列出來。
