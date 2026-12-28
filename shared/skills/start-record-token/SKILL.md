---
name: start-record-token
description: 開始記錄目前這個對話花了多少 token，之後用 /stop-record-token 結算並寫進 token_record.md。使用者輸入 /start-record-token，或說「開始記錄 token」「開始算額度」「放棄這次 token 記錄」「我換方案了」「1% 等於多少用量」時使用。
---

# 開始記錄 token

記錄本身也會用到額度：只做下面的步驟，不讀對話紀錄，不多做說明。

1. 查官方百分比：呼叫 `mcp__ccd_session_mgmt__get_usage`（沒載入就先用 ToolSearch 查 `select:mcp__ccd_session_mgmt__get_usage`）。沒有這個工具（例如在終端機的 Claude Code）或查不到，就略過，不要用別的方法找。
2. 用 Bash 執行這個 skill 資料夾裡的 `tokenctl`，**不要先 cd 到別處**：

```bash
tokenctl start --five <5-hour limit 的 percentUsed> --five-reset <它的 resetsAt> --week <Weekly · all models 的 percentUsed> --week-reset <它的 resetsAt>
```

沒查到的那一組就不要帶；`resetsAt` 照原文貼。

3. 把程式印出的結果用一句話告訴使用者。

其他用法（不用查百分比）：

| 使用者的意思 | 參數 |
|---|---|
| 放棄這次記錄 | `cancel` |
| 有沒有在記錄、1% 約等於多少 | `status` |
| 我換方案了（升級、降級） | `plan-changed` |
| 把某些專案列入校正 | `projects 專案全名 …` |
