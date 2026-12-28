---
name: stop-record-token
description: 結算 /start-record-token 之後這個對話花了多少 token、約占 5 小時上限與週上限多少，寫進 assistant-speaker-for-c 的 token_record.md。使用者輸入 /stop-record-token，或說「停止記錄 token」「結算 token」「這段花了多少額度」時使用。
---

# 停止記錄 token

結算本身也會用到額度：只做下面的步驟，不讀對話紀錄，也不讀 token_record.md。

1. 查官方百分比：呼叫 `mcp__ccd_session_mgmt__get_usage`（沒載入就先用 ToolSearch 查 `select:mcp__ccd_session_mgmt__get_usage`）。沒有這個工具或查不到，就略過，不要用別的方法找。
2. 用 Bash 執行這個 skill 資料夾裡的 `tokenctl`，**不要先 cd 到別處**：

```bash
tokenctl stop --five <5-hour limit 的 percentUsed> --five-reset <它的 resetsAt> --week <Weekly · all models 的 percentUsed> --week-reset <它的 resetsAt>
```

沒查到的那一組就不要帶；`resetsAt` 照原文貼。

程式說這個對話沒有在記錄、但列出同一個專案還沒結算的一段時（用過 `/clear` 之後對話會換編號），告訴使用者那一段是什麼時候開始的，問要不要結算。要的話，照它印的加上 `--session <編號>` 再執行一次。

3. 告訴使用者：加權用量、約占 5 小時上限和週上限多少，以及程式有印出時，其他對話或別處用了多少。「約占」是估算，數字照程式印的說，不要自己換算。美元只是比較用的單位，不是要付的錢。
