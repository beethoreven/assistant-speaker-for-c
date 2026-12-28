#!/bin/bash
# 做出 Mac 安裝檔：mac/dist/assistant-speaker-for-c-<版本>-mac-<晶片>.dmg
# 裡面只有一個 App，背景程式、Python、套件和 uv 都放在 App 的 Contents/Resources/backend，不用另外安裝，也不用 clone repo。
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
SHARED=$(cd ../shared && pwd)
. "$SHARED/scripts/fetch.sh"
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' "$SHARED/pyproject.toml" | head -1)
ARCH=$(uname -m)
BUILD="$(date +%Y%m%d%H%M%S)-$(git describe --always --dirty)"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

./scripts/bundle-mac.sh | tail -1
APP_VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' Cargo.toml | head -1)
mkdir "$WORK/dmg"
BUNDLE="$WORK/dmg/語音助教.app" # 裝好之後看到的名稱；App 裡和背景程式都照這個路徑找
cp -R "dist/assistant-speaker-for-c-desktop-$APP_VERSION.app" "$BUNDLE"

# 程式本體。放成跟 shared/ 一樣的樣子，裡面的路徑就不用另外處理
BACKEND="$BUNDLE/Contents/Resources/backend"
mkdir "$BACKEND"
(cd "$SHARED" && cp -R assistant_speaker_for_c hook-scripts skills pyproject.toml "$BACKEND/")
printf '{"version": "%s", "build": "%s"}\n' "$VERSION" "$BUILD" > "$BACKEND/build.json"

# Python：uv 提供的版本可以整個資料夾搬走
uv python install -q --no-bin --managed-python "$(cat "$SHARED/.python-version")"
PYTHON=$(uv python find --managed-python --no-project "$(cat "$SHARED/.python-version")")
cp -R "$(cd "$(dirname "$(realpath "$PYTHON")")/.." && pwd)" "$BACKEND/.venv"
VENV="$BACKEND/.venv"
[ -x "$VENV/bin/python" ]
rm -f "$VENV"/lib/python3.*/EXTERNALLY-MANAGED
(cd "$SHARED" && uv export -q --frozen --no-dev) > "$WORK/requirements.txt"
uv pip install -q --require-hashes --python "$VENV/bin/python" --link-mode copy --only-binary :all: -r "$WORK/requirements.txt"
# uv 用 PyPI 上的官方版本：Homebrew 可能在這台編譯，會帶著家目錄路徑
uv pip install -q --require-hashes --python "$VENV/bin/python" --target "$WORK/uv" --only-binary :all: -r "$SHARED/scripts/uv_requirements.txt"
cp "$WORK/uv/bin/uv" "$VENV/bin/uv"
# GitHub 的登入工具，備份用。授權條款要一起附上
fetch_gh "macOS_${ARCH/x86_64/amd64}"
PROGRAM=$(find "$FETCHED" -type f -path '*/bin/gh')
TERMS="$(dirname "$PROGRAM")/../LICENSE"
[ -f "$PROGRAM" ] && [ -f "$TERMS" ] || { echo "下載的 gh 裡找不到執行檔或授權條款" >&2; exit 1; }
cp "$PROGRAM" "$VENV/bin/gh"
cp "$TERMS" "$VENV/bin/gh.LICENSE"
"$VENV/bin/gh" --version > /dev/null
# 不讀使用者自己用 pip install --user 裝的套件：版本對不上時背景服務會起不來
cat > "$(echo "$VENV"/lib/python3.*/site-packages)/sitecustomize.py" <<'PY'
import site
import sys

_user = site.getusersitepackages()
sys.path[:] = [path for path in sys.path if path != _user]
site.ENABLE_USER_SITE = False
PY

# 用不到的不放：開發工具、圖形介面、套件自己的測試
(cd "$VENV" && rm -rf include share BUILD bin/idle* bin/pip* bin/pydoc* bin/python*-config \
    lib/python3.*/{idlelib,ensurepip,tkinter,turtledemo,test,pydoc_data,config-*} lib/python3.*/site-packages/{pip,pip-*} lib/{tcl,tk,itcl,thread,pkgconfig}*)
find "$VENV/lib" -type d -name tests -path '*site-packages/*' -prune -exec rm -rf {} +
find "$BACKEND" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$BACKEND" -name .DS_Store -delete
# Python 記著自己原本裝在哪裡，改掉才不會帶著這台電腦的家目錄路徑
sed -i '' "s|$HOME|/build|g" "$VENV"/lib/python3.*/_sysconfigdata_*.py
for LIBRARY in "$VENV"/lib/libpython3.*.dylib; do
    install_name_tool -id "@rpath/$(basename "$LIBRARY")" "$LIBRARY" 2>/dev/null
    codesign --force --sign - "$LIBRARY" # 改過內容，原本的簽章就對不上
done
# 先編譯好，執行時就不會再寫檔案進 App：App 的內容一變，簽章就對不上
"$VENV/bin/python" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$BACKEND"
"$VENV/bin/python" -P -c "import sys; sys.path.insert(0, '$BACKEND')
import compression.zstd, anthropic, numpy, opencc, scipy.ndimage, scipy.signal, PIL.Image, assistant_speaker_for_c.dashboard, assistant_speaker_for_c.app_setup"

"$VENV/bin/python" -P "$SHARED/scripts/licenses.py" "$VENV" "$WORK/uv" "$ROOT" "$BUNDLE/Contents/Resources/licenses.txt"

codesign --force --sign - "$BUNDLE"
codesign --verify --strict "$BUNDLE"

ln -s /Applications "$WORK/dmg/Applications"
mkdir -p dist
DMG="$ROOT/dist/assistant-speaker-for-c-$VERSION-mac-$ARCH.dmg"
hdiutil create -quiet -ov -volname "語音助教" -srcfolder "$WORK/dmg" -fs HFS+ -format ULFO "$DMG"
du -h "$DMG"
