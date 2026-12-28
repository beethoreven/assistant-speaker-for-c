"""把安裝檔裡每一個別人寫的東西的授權條款，集中成一份給使用者看的文字檔。由打包腳本執行。

用法：python shared/scripts/licenses.py <附的 Python 資料夾> <uv 的安裝資料夾> <Mac：Rust 專案；Windows：打包好的 App 資料夾> <輸出檔>
任何一個找不到授權就失敗：少附一份就不能發布。
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
from importlib.metadata import Distribution, distributions
from pathlib import Path

WORDS = ("license", "licence", "copying", "notice", "unlicense", "copyright")


def _texts(paths: list[Path]) -> list[str]:
    return [path.read_text(encoding="utf-8", errors="replace").strip() for path in sorted(set(paths)) if path.is_file()]


def _named(folder: Path) -> list[Path]:
    return [path for path in folder.iterdir() if path.name.lower().startswith(WORDS)]


def python_packages(folder: Path) -> list[tuple[str, str, list[str]]]:
    found = []
    for item in distributions(path=[str(folder)]):
        files = [Path(str(item.locate_file(file))) for file in item.files or [] if Path(file).name.lower().startswith(WORDS)]
        found.append((f"{item.metadata['Name']} {item.version}", _declared(item), _texts(files)))
    return found


def _declared(item: Distribution) -> str:
    meta = item.metadata
    classifiers = [value.split("::")[-1].strip() for value in meta.get_all("Classifier") or [] if value.startswith("License ::")]
    return meta.get("License-Expression") or ", ".join(classifiers) or (meta.get("License") or "").strip().split("\n")[0]


def crates(project: Path) -> list[tuple[str, str, list[str]]]:
    """真的會編進執行檔的套件：只在建置時用的不算。"""
    target = {"x86_64": "x86_64", "arm64": "aarch64", "AMD64": "x86_64"}[platform.machine()] + ("-pc-windows-msvc" if sys.platform == "win32" else "-apple-darwin")
    data = json.loads(subprocess.run(["cargo", "metadata", "--format-version", "1", "--locked", "--filter-platform", target],
                                     cwd=project, check=True, capture_output=True, text=True, encoding="utf-8").stdout)
    nodes, packages = {node["id"]: node for node in data["resolve"]["nodes"]}, {item["id"]: item for item in data["packages"]}
    seen, waiting = set(), [data["resolve"]["root"]]
    while waiting:
        current = waiting.pop()
        if current not in seen:
            seen.add(current)
            waiting += [dep["pkg"] for dep in nodes[current]["deps"] if any(kind["kind"] is None for kind in dep["dep_kinds"])]
    seen.discard(data["resolve"]["root"])
    return [(f"{item['name']} {item['version']}", item["license"] or "", _texts(_named(Path(item["manifest_path"]).parent)) or _mit(item))
            for item in (packages[key] for key in sorted(seen))]


def _mit(item: dict) -> list[str]:
    """有些套件只寫了授權名稱，沒把條款放進去。MIT 要求附上版權聲明和條款，照它登記的作者補上。"""
    if "MIT" not in (item["license"] or ""):
        return []
    terms = (Path(__file__).resolve().parents[2] / "LICENSE").read_text(encoding="utf-8")
    owner = ", ".join(item["authors"]) or f"the {item['name']} contributors"
    return [f"MIT License\n\nCopyright (c) {owner}\n{item['repository'] or ''}\n\n" + terms[terms.index("Permission is hereby"):].strip()]


def windows_app(app: Path) -> list[tuple[str, str, list[str]]]:
    """Windows 的 App 是 C#，沒有用到 Rust 套件；裡面別人寫的是 .NET 和人物引擎，條款由 bundle-windows.sh 一起放好。"""
    return [
        (".NET（Microsoft.NETCore.App、Microsoft.WindowsDesktop.App）", "", _texts([app / "dotnet" / "LICENSE.txt"])),
        (".NET 裡用到的其他軟體", "", _texts([app / "dotnet" / "ThirdPartyNotices.txt"])),
        ("p2l-runtime（人物引擎）", "", _texts([app / "p2l-runtime-LICENSE.txt"])),
        ("p2l-runtime 裡用到的其他軟體", "", _texts([app / "p2l-runtime-ThirdPartyNotices.md"])),
    ]


def main(venv: Path, uv: Path, project: Path, out: Path) -> int:
    library = next(iter(venv.glob("lib/python3.*")), venv / "Lib")
    windows = not (venv / "bin").is_dir()
    program = venv if windows else venv / "bin"
    items = [
        ("Python", "PSF-2.0", _texts([library / "LICENSE.txt", venv / "LICENSE.txt"])),
        *([] if windows else [("python-build-standalone（附的 Python 就是它做的，裡面有 OpenSSL、SQLite 等函式庫）", "各自的授權見 https://github.com/astral-sh/python-build-standalone", [])]),
        ("GitHub CLI (gh)", "MIT", _texts([program / "gh.LICENSE"])),
        *python_packages(uv), *sorted(python_packages(library / "site-packages"), key=lambda item: item[0].lower()), *(windows_app if windows else crates)(project),
    ]
    if unknown := [name for name, declared, texts in items if not declared and not texts]:
        print(f"找不到授權條款：{'、'.join(unknown)}", file=sys.stderr)
        return 1
    parts = ["語音助教用到的開放原始碼軟體\n\n語音助教本身是 MIT 授權。安裝檔裡還有下面這些軟體，各自照它們的授權條款使用。\n"]
    parts += [f"{'=' * 78}\n{name}\n授權：{declared or '見下'}\n{'=' * 78}\n\n" + "\n\n".join(texts) + "\n" for name, declared, texts in items]
    out.write_text("\n".join(parts), encoding="utf-8", newline="\n")
    print(f"授權聲明：{len(items)} 項")
    return 0


if __name__ == "__main__":
    sys.exit(main(*map(Path, sys.argv[1:5])))
