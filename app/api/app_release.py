"""App 更新包发布接口：作为 GitHub Releases 之外的兜底更新源（公开，无需登录）。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter(prefix="/api/app/releases", tags=["app-release"])

VERSION_RE = re.compile(r"^[0-9A-Za-z._-]+$")
APK_NAME = "agora.apk"
APK_MEDIA_TYPE = "application/vnd.android.package-archive"
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "release_assets" / "android"


def release_dir() -> Path:
    """每次请求读取环境变量，便于测试与运行时替换挂载目录。"""
    raw = os.getenv("APP_RELEASE_DIR")
    return (Path(raw) if raw else DEFAULT_DIR).resolve()


def is_valid_version(version: str) -> bool:
    return bool(VERSION_RE.fullmatch(version)) and version not in {".", ".."}


def _no_release() -> JSONResponse:
    return JSONResponse(status_code=404, content={"success": False, "reason": "no_release"})


@router.get("/android/latest")
async def android_latest():
    manifest = release_dir() / "latest.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        version = str(data["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return _no_release()
    if not is_valid_version(version):
        return _no_release()
    return {
        "success": True,
        "version": version,
        "notes": data.get("notes", ""),
        "size": data.get("size"),
        "sha256": data.get("sha256"),
        "url": f"/api/app/releases/android/{version}/{APK_NAME}",
        "released_at": data.get("released_at"),
    }


@router.get("/android/{version}/agora.apk")
async def android_apk(version: str):
    if not is_valid_version(version):
        return JSONResponse(status_code=400, content={"success": False, "reason": "invalid_version"})
    base = release_dir()
    target = (base / version / APK_NAME).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        return JSONResponse(status_code=404, content={"success": False, "reason": "not_found"})
    # FileResponse 自带 Range(206)、ETag、Last-Modified 支持
    return FileResponse(
        target,
        media_type=APK_MEDIA_TYPE,
        filename=f"Agora-android-{version}.apk",
    )
