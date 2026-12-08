import json
import sys
from pathlib import Path

import pytest

APK_BYTES = bytes(range(256)) * 40  # 10240 字节


@pytest.fixture
def release_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_RELEASE_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def published(release_dir):
    ver = release_dir / "1.0.10"
    ver.mkdir()
    (ver / "agora.apk").write_bytes(APK_BYTES)
    (release_dir / "latest.json").write_text(json.dumps({
        "version": "1.0.10", "notes": "修复若干问题", "size": len(APK_BYTES),
        "sha256": "abc", "released_at": "2026-12-08T08:22:00Z",
    }, ensure_ascii=False), encoding="utf-8")
    return release_dir


async def test_latest_without_manifest_404(client, release_dir):
    r = await client.get("/api/app/releases/android/latest")
    assert r.status_code == 404
    assert r.json() == {"success": False, "reason": "no_release"}


async def test_latest_with_manifest(client, published):
    r = await client.get("/api/app/releases/android/latest")
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "success": True, "version": "1.0.10", "notes": "修复若干问题",
        "size": len(APK_BYTES), "sha256": "abc",
        "url": "/api/app/releases/android/1.0.10/agora.apk",
        "released_at": "2026-12-08T08:22:00Z",
    }


async def test_apk_download(client, published):
    r = await client.get("/api/app/releases/android/1.0.10/agora.apk")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.android.package-archive"
    assert 'filename="Agora-android-1.0.10.apk"' in r.headers["content-disposition"]
    assert "etag" in r.headers and "last-modified" in r.headers
    assert r.headers.get("accept-ranges") == "bytes"
    assert r.content == APK_BYTES


async def test_apk_range(client, published):
    r = await client.get("/api/app/releases/android/1.0.10/agora.apk",
                         headers={"Range": "bytes=100-1099"})
    assert r.status_code == 206
    assert r.headers["content-length"] == "1000"
    assert r.headers["content-range"] == f"bytes 100-1099/{len(APK_BYTES)}"
    assert r.content == APK_BYTES[100:1100]


async def test_apk_missing_404(client, published):
    r = await client.get("/api/app/releases/android/9.9.9/agora.apk")
    assert r.status_code == 404


@pytest.mark.parametrize("path", [
    "/api/app/releases/android/1.0$10/agora.apk",
    "/api/app/releases/android/%2e%2e/agora.apk",
    "/api/app/releases/android/..%2f..%2fetc/agora.apk",
    "/api/app/releases/android/../../latest.json",
])
async def test_invalid_version_and_traversal_rejected(client, published, path):
    r = await client.get(path)
    assert r.status_code in (400, 404)
    assert r.headers["content-type"] != "application/vnd.android.package-archive"


def test_publish_script(tmp_path, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import publish_android_release as pub

    apk = tmp_path / "Agora-android-v1.0.10.apk"
    apk.write_bytes(APK_BYTES)
    notes = tmp_path / "notes.md"
    notes.write_text("新增兜底更新源", encoding="utf-8")
    out = tmp_path / "out"
    assert pub.main([str(apk), "--notes-file", str(notes), "--dir", str(out)]) == 0
    data = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    assert data["version"] == "1.0.10"
    assert data["notes"] == "新增兜底更新源"
    assert data["size"] == len(APK_BYTES)
    assert len(data["sha256"]) == 64
    assert (out / "1.0.10" / "agora.apk").read_bytes() == APK_BYTES
