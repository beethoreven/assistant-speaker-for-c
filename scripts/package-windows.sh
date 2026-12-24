#!/bin/bash
# 做出 Windows 安裝檔（在 Git Bash 裡執行）：dist/assistant-arthur-<版本>-windows-x64.exe
# 裝好之後是一個資料夾：App 本身，加上 backend/ 裡的背景程式、Python、套件和 uv，不用另外安裝，也不用 clone repo。對應 Mac 的 package-mac.sh。
# 需要 uv、.NET 11 SDK（不在 PATH 就設 DOTNET_ROOT）、Inno Setup 7（不在 PATH 就設 ISCC 指到 ISCC.exe）。
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
BUILD="$(date +%Y%m%d%H%M%S)-$(git describe --always --dirty)"
# 有些套件的檔名很長，repo 放得太深會超過 Windows 一個路徑 260 個字的上限
ROOT=$(cygpath -w "$PWD")
[ ${#ROOT} -le 40 ] || { echo "資料夾的路徑太長，最多 40 個字：請把 repo 放到比較短的位置再打包（$ROOT）" >&2; exit 1; }

# 全部在 repo 底下做，不用系統的暫存資料夾：防毒會把 AppData\Local 裡剛產生的 exe 丟進沙箱
STAGE="$PWD/dist/windows-x64"
rm -rf "$STAGE"
export TMPDIR="$STAGE/tmp" TMP="$STAGE/tmp" TEMP="$STAGE/tmp"
APP="$STAGE/app"
BACKEND="$APP/backend"
mkdir -p "$TMP" "$APP"
ISCC=${ISCC:-$(command -v iscc || echo "$(cygpath -u "$LOCALAPPDATA")/Programs/Inno Setup 7/ISCC.exe")}
[ -x "$ISCC" ] || { echo "找不到 Inno Setup 7：請設定 ISCC" >&2; exit 1; }

(cd desktop && ./scripts/bundle-windows.sh)
cp -R desktop/dist/windows/. "$APP/"
mkdir -p "$BACKEND/.venv"

# 程式本體。放成跟 repo 一樣的樣子，裡面的路徑就不用另外處理
cp -R assistant_arthur hooks skills pyproject.toml "$BACKEND/"
printf '{"version": "%s", "build": "%s"}\n' "$VERSION" "$BUILD" > "$BACKEND/build.json"

# 下載固定的版本、核對雜湊，解開放在 dist/<名稱>-<版本>/，下次不用再下載
fetch() { # 名稱 版本 網址 雜湊
    FETCHED="dist/$1-$2"
    if [ ! -d "$FETCHED" ]; then
        rm -rf "dist/$1"-*
        curl -fsSL -o "$FETCHED.zip" "$3"
        echo "$4 *$FETCHED.zip" | sha256sum --check --quiet
        unzip -q "$FETCHED.zip" -d "$FETCHED.new"
        mv "$FETCHED.new" "$FETCHED"
        rm "$FETCHED.zip"
    fi
}

# Python：官方放在 NuGet 的版本，整個資料夾可以搬走。不用 uv 提供的：它的 python.exe 沒有簽章，會被防毒當成病毒收走。
# 放在 .venv/Scripts，程式裡找 Python 的路徑就跟 repo 的 venv 一樣
PYTHON=3.14.11
[ "${PYTHON%.*}" = "$(cat .python-version)" ] || { echo "PYTHON 要跟 .python-version 一樣" >&2; exit 1; }
fetch python "$PYTHON" "https://api.nuget.org/v3-flatcontainer/python/$PYTHON/python.$PYTHON.nupkg" 8a4fa1ea5416120d30b6488ac4757cd0ccca3f132e3b7da22d696ccad30090ae
HERE="$BACKEND/.venv/Scripts"
cp -R "$FETCHED/tools" "$HERE"
uv export -q --frozen --no-dev --no-hashes > "$STAGE/requirements.txt"
uv pip install -q --python "$HERE/python.exe" --link-mode copy --only-binary :all: -r "$STAGE/requirements.txt"
UV=$(realpath "$(command -v uv)")
cp "${UV%.exe}.exe" "$HERE/uv.exe"
# 執行檔裡沒有授權條款，PyPI 上同一版的套件才有
uv pip install -q --python "$HERE/python.exe" --target "$STAGE/uv" --only-binary :all: "uv==$(uv --version | cut -d' ' -f2)"
# GitHub 的登入工具，備份用。授權條款要一起附上
GH=2.108.0
fetch gh "$GH" "https://github.com/cli/cli/releases/download/v$GH/gh_${GH}_windows_amd64.zip" fbf16c540c4c167fd0b55da15e52cd62ee47a36bdb54e3092583699eff301ef7
cp "$FETCHED/bin/gh.exe" "$HERE/gh.exe"
cp "$FETCHED/LICENSE" "$HERE/gh.LICENSE"

# 用不到的不放：開發工具、套件自己的測試
(cd "$HERE" && rm -rf include libs Scripts Lib/{ensurepip,pydoc_data} Lib/site-packages/{pip,pip-*})
find "$HERE/Lib/site-packages" -type d -name tests -prune -exec rm -rf {} +
# 不用使用者自己另外裝的套件（pip install --user），版本對不上會壞掉
printf 'import site\nimport sys\n\nsys.path[:] = [place for place in sys.path if place != site.USER_SITE]\n' > "$HERE/Lib/site-packages/sitecustomize.py"
find "$BACKEND" -name __pycache__ -type d -prune -exec rm -rf {} +
# 先編譯好，執行時就不會再寫檔案進安裝資料夾：解除安裝才刪得乾淨
LONG='\\?\'$(cygpath -w "$BACKEND") # 有些套件的路徑很長，這種寫法才能超過 260 個字
"$HERE/python.exe" -m compileall -q -j 0 -s "$LONG" --invalidation-mode unchecked-hash "$LONG"
"$HERE/python.exe" -P -c "import sys; sys.path.insert(0, sys.argv[1])
import ctypes, sqlite3, ssl, winsound, anthropic, numpy, opencc, scipy.ndimage, scipy.signal, PIL.Image, assistant_arthur.dashboard, assistant_arthur.app_setup
from assistant_arthur import state
assert state.packaged() and state.venv_python(windowed=True).exists(), state.venv_python()" "$(cygpath -m "$BACKEND")"
"$HERE/uv.exe" --version > /dev/null
"$HERE/gh.exe" --version > /dev/null
"$HERE/python.exe" -P scripts/licenses.py "$HERE" "$STAGE/uv" "$APP" "$APP/licenses.txt"

rm -rf "$STAGE/requirements.txt" "$STAGE/uv"
"$HERE/python.exe" scripts/installer_art.py desktop/assets/icon.png "$VERSION" "$STAGE/art"
"$ISCC" --quiet "--define=Version=$VERSION" "--define=Stage=$(cygpath -w "$APP")" "--define=Art=$(cygpath -w "$STAGE/art")" "--output-dir=$(cygpath -w "$PWD/dist")" "--output-filename=assistant-arthur-$VERSION-windows-x64" scripts/installer.iss
rm -rf "$TMP" "$STAGE/art"
du -h "dist/assistant-arthur-$VERSION-windows-x64.exe"
