---
name: auto-block-credential
description: 金鑰檔防護的開關。平常 Claude 可以找金鑰和密碼檔，不能打開；需要 Claude 讀的時候，用這個暫時開放。只有使用者親手輸入才有效：/auto-block-credential open 90（分鐘）、open 2h、close、status、off（整個關掉）。
argument-hint: open 90｜open 2h｜close｜status｜off
disable-model-invocation: true
allowed-tools: Bash(~/.claude/skills/auto-block-credential/credentialctl *)
---

使用者輸入了 `/auto-block-credential $ARGUMENTS`。開關已經由下面的指令處理完，不要再執行任何指令。

結果（就是目前的狀態）：

!`~/.claude/skills/auto-block-credential/credentialctl $ARGUMENTS || true`

用一兩句話告訴使用者目前是防護中、開放到幾點，還是整個關掉了。

- 結果是「用法」或時間寫錯時，說明可以怎麼輸入：`open 90`（分鐘）、`open 2h`（最長 24 小時）、`close`、`status`、`off`。
- 開放只代表使用者准許讀，不代表現在就要去讀。只讀使用者這次要求的那個檔案，讀之前仍會問他；不要把金鑰的值寫進回覆。
- 如果使用者開放之前，有哪一步因為被擋而沒做，提醒他現在可以單獨重做那一步。
- 關掉之後這個 skill 也會消失。要再打開，用 `/assistant-speaker-for-c on 金鑰檔防護`，或在語音助教的總覽頁打開。
