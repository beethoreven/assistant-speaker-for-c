# 語音助教（assistant-speaker-for-c）Windows 一鍵安裝：可以重複執行。對應 Mac 的 mac/install.sh。
# 1. 安裝 Python 與套件（uv sync，venv 建在 shared/.venv）
# 2. 把 shared/skills/ 底下的 skill 用目錄連結掛到 ~/.claude/skills/
# 3. 把 hook 合併進 ~/.claude/settings.json（先備份原檔）
# 4. 裝好全域備份的每日排程（總開關打開才會真的備份）與儀表板（登入時啟動），都用工作排程器
# 5. 提示微軟語音金鑰放哪裡
#
# 有些防毒軟體的自動沙箱會攔下從 AppData\Local 執行的、剛產生的 exe，嚴重時會藍屏：repo、venv 要放在 AppData\Local 以外，
# uv 的快取與它下載的 Python 用 UV_CACHE_DIR、UV_PYTHON_INSTALL_DIR 指到同一顆磁碟（見 README 的架設 SOP）。
$ErrorActionPreference = 'Stop'
$program = Join-Path (Split-Path $PSScriptRoot) 'shared'
Set-Location $program

if ($PSScriptRoot -match 'AppData\\Local') {
  Write-Host "repo 在 AppData\Local 底下，venv 的 exe 會被防毒沙箱攔下。請把 repo 移到別的位置（例如 D:\Codebase）再執行。"
  exit 1
}
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) {
  Write-Host "找不到 uv。請先照 README「架設 SOP」安裝 uv，然後重新執行 windows\install.ps1"
  exit 1
}
foreach ($name in 'UV_CACHE_DIR', 'UV_PYTHON_INSTALL_DIR') {
  $value = [Environment]::GetEnvironmentVariable($name, 'Process')
  if (-not $value) { $value = [Environment]::GetEnvironmentVariable($name, 'User') }
  if (-not $value) {
    Write-Host "沒有設定 $name：uv 會把快取或 Python 放進 AppData，可能觸發防毒沙箱。請先照 README 設定。"
    exit 1
  }
  Set-Item "env:$name" $value
}
$env:PYTHONUTF8 = '1'
$py = Join-Path $program '.venv\Scripts\python.exe'

Write-Host '== 安裝 Python 與套件'
& $uv.Source sync
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host '== skill 連結與 hook'
& $py -m assistant_speaker_for_c.install
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host '== 全域備份排程'
& $py -m assistant_speaker_for_c.backup install-schedule
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host '== 儀表板（登入時自動啟動）'
& $py -m assistant_speaker_for_c.dashboard install-service
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$configHome = if ($env:XDG_CONFIG_HOME) { $env:XDG_CONFIG_HOME } else { Join-Path $HOME '.config' }
$key = Join-Path $configHome 'assistant-speaker-for-c\azure.env'
Write-Host '== 微軟語音金鑰'
if (Test-Path $key) {
  Write-Host '已找到金鑰檔。'
} else {
  Write-Host "還沒有金鑰檔（沒有的話朗讀會改用 Windows 內建的聲音）。要用神經語音請建立：$key"
  Write-Host '內容兩行（值到 Azure 入口網站的語音服務資源「金鑰和端點」頁複製）：'
  Write-Host '  AZURE_SPEECH_KEY=你的金鑰'
  Write-Host '  AZURE_SPEECH_REGION=你的區域，例如 eastasia'
}

Write-Host ''
Write-Host '完成。重新開啟 Claude 桌面 App 讓 hook 與 skill 生效。'
Write-Host '要打開每天中午的全域備份：'
Write-Host '  1. 登入 GitHub：gh auth login'
Write-Host ('  2. 選備份位置：cd "' + $program + '"; .\.venv\Scripts\python.exe -m assistant_speaker_for_c.backup place')
Write-Host '     選好會自動打開「備份」；這次才新建備份 repo 的話，「全域備份」也一起打開'
Write-Host '  3. 還沒打開的，在 Claude Code 說「/assistant-speaker-for-c on 備份」，再說「/assistant-speaker-for-c on 全域備份」'
Write-Host '還原舊電腦的設定：見 README 的 Part C。'
