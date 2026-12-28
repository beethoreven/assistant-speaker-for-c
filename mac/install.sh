#!/bin/bash
# 語音助教（assistant-speaker-for-c）一鍵安裝：可以重複執行。
# 1. 安裝 Python 與套件（uv sync）
# 2. 把 shared/skills/ 底下的 skill 連結到 ~/.claude/skills/
# 3. 把 hook 合併進 ~/.claude/settings.json（先備份原檔）
# 4. 裝好全域備份的每日排程（總開關打開才會真的備份）與儀表板服務
# 5. 提示微軟語音金鑰放哪裡
set -euo pipefail
cd "$(dirname "$0")/../shared"

if ! command -v uv >/dev/null 2>&1; then
  echo "找不到 uv。請先安裝：brew install uv，然後重新執行 mac/install.sh"
  exit 1
fi

echo "== 安裝 Python 與套件"
uv sync

echo "== skill 連結與 hook"
.venv/bin/python -m assistant_speaker_for_c.install

echo "== 全域備份排程"
.venv/bin/python -m assistant_speaker_for_c.backup install-schedule

echo "== 儀表板（登入時自動啟動）"
.venv/bin/python -m assistant_speaker_for_c.dashboard install-service

key="${XDG_CONFIG_HOME:-$HOME/.config}/assistant-speaker-for-c/azure.env"
echo "== 微軟語音金鑰"
if [ -f "$key" ]; then
  chmod 600 "$key"
  echo "已找到金鑰檔。"
else
  echo "還沒有金鑰檔（沒有的話朗讀會改用 macOS 內建聲音）。要用神經語音請建立："
  echo "  $key"
  echo "內容兩行（值到 Azure 入口網站的語音服務資源「金鑰和端點」頁複製）："
  echo "  AZURE_SPEECH_KEY=你的金鑰"
  echo "  AZURE_SPEECH_REGION=你的區域，例如 eastasia"
  echo "然後執行：chmod 600 \"$key\""
fi

echo
echo "完成。重新開啟 Claude Code 讓 hook 與 skill 生效。"
echo "要打開每天中午的全域備份："
echo "  1. 登入 GitHub：gh auth login"
echo "  2. 選備份位置：cd \"$PWD\" && ./skills/assistant-speaker-for-c/backupctl place"
echo "     選好會自動打開「備份」；這次才新建備份 repo 的話，「全域備份」也一起打開"
echo "  3. 還沒打開的，在 Claude Code 說「/assistant-speaker-for-c on 備份」，再說「/assistant-speaker-for-c on 全域備份」"
echo "還原舊電腦的設定：見 README 的 Part C。"
