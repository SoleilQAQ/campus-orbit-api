"""发布安卓更新包到兜底更新目录。

用法：
    uv run python scripts/publish_android_release.py <apk路径> [--notes-file <md>] [--version <v>] [--dir <发布目录>]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

VERSION_RE = re.compile(r"^[0-9A-Za-z._-]+$")
FILENAME_VERSION_RE = re.compile(r"[vV-](\d+(?:\.\d+)+(?:[0-9A-Za-z._-]*?))\.apk$")
DEFAULT_DIR = Path(__file__).resolve().parents[1] / "release_assets" / "android"
KEEP = 2


def parse_version(apk: Path) -> str | None:
    m = FILENAME_VERSION_RE.search(apk.name)
    return m.group(1) if m else None


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="发布安卓更新包")
    p.add_argument("apk", type=Path)
    p.add_argument("--notes-file", type=Path)
    p.add_argument("--version")
    p.add_argument("--dir", type=Path,
                   default=Path(os.getenv("APP_RELEASE_DIR") or DEFAULT_DIR))
    a = p.parse_args(argv)

    if not a.apk.is_file():
        print(f"错误：APK 不存在：{a.apk}", file=sys.stderr)
        return 2
    version = a.version or parse_version(a.apk)
    if not version or not VERSION_RE.fullmatch(version) or version in {".", ".."}:
        print("错误：无法确定合法版本号，请用 --version 指定（仅允许 [0-9A-Za-z._-]）", file=sys.stderr)
        return 2
    notes = a.notes_file.read_text(encoding="utf-8").strip() if a.notes_file else ""

    out_dir: Path = a.dir.resolve()
    ver_dir = out_dir / version
    ver_dir.mkdir(parents=True, exist_ok=True)
    dest = ver_dir / "agora.apk"
    shutil.copyfile(a.apk, dest)

    manifest = {
        "version": version,
        "notes": notes,
        "size": dest.stat().st_size,
        "sha256": sha256_of(dest),
        "released_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    latest = out_dir / "latest.json"
    tmp = latest.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(latest)

    print(f"已发布 {version}  size={manifest['size']}  sha256={manifest['sha256']}")
    print("需要上传/挂载到服务器发布目录的文件：")
    print(f"  {dest}")
    print(f"  {latest}")

    versions = sorted(
        (d for d in out_dir.iterdir() if d.is_dir() and (d / "agora.apk").is_file()),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    old = versions[KEEP:]
    if old:
        print(f"提示：保留策略为最近 {KEEP} 版，以下旧版本未自动删除，请手动清理：")
        for d in old:
            print(f"  {d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
