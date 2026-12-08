from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest

import app.platform.routes as platform_routes
import app.platform.services as platform_services
from app.main import app
from app.platform.deps import get_current_user
from app.platform.services import AuthService, StudentService
from app.platform.settings import platform_settings


@pytest.mark.asyncio
async def test_query_student_requires_authentication(client):
    response = await client.get("/api/query/student", params={"keyword": "student-1"})

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_query_student_forbids_student(client):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role="student")
    try:
        response = await client.get(
            "/api/query/student",
            params={"keyword": "student-1"},
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_query_student_allows_admin(monkeypatch, client):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role="admin")

    async def fake_search_students(self, keyword):
        assert keyword == "student-1"
        return {"items": [{"studentId": "student-1"}]}

    monkeypatch.setattr(
        platform_routes.PlatformRepo,
        "search_students",
        fake_search_students,
    )
    try:
        response = await client.get(
            "/api/query/student",
            params={"keyword": "student-1"},
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "data": {"items": [{"studentId": "student-1"}]},
        "message": "",
    }


@pytest.mark.asyncio
async def test_student_grades_forwards_caliber_and_refresh(monkeypatch):
    calls: dict[str, object] = {}

    class FakeAcademicService:
        def __init__(self, db):
            self.db = db

        async def grades(self, **kwargs):
            calls.update(kwargs)
            return {"success": True, "caliber": kwargs["caliber"]}

    monkeypatch.setattr(platform_services, "AcademicService", FakeAcademicService)

    service = StudentService(object(), UUID("00000000-0000-0000-0000-000000000001"))

    async def fake_session_id() -> str:
        return "academic-session"

    monkeypatch.setattr(service, "_get_acad_session_id", fake_session_id)

    result = await service.get_grades(
        "2024-2025-1",
        caliber="all",
        refresh=True,
    )

    assert result == {
        "ok": True,
        "data": {"success": True, "caliber": "all"},
    }
    assert calls == {
        "session_id": "academic-session",
        "semester": "2024-2025-1",
        "caliber": "all",
        "request_id": None,
        "refresh": True,
    }


class _FakeRedis:
    def __init__(self, user_id: str):
        self.tokens = {"auth:refresh:refresh-1": user_id}
        self.issued: list[tuple[str, str, int]] = []

    async def getdel(self, key: str):
        return self.tokens.pop(key, None)

    async def set(self, key: str, value: str, *, ex: int):
        self.issued.append((key, value, ex))
        return True


class _FakeDB:
    def __init__(self, user):
        self.user = user

    async def get(self, model, user_id):
        return self.user


@pytest.mark.asyncio
async def test_refresh_token_is_rotated_and_single_use(monkeypatch):
    user_id = UUID("00000000-0000-0000-0000-000000000002")
    user = SimpleNamespace(id=user_id, role="student", is_enabled=True)
    setattr(user, "username", "student-1")
    redis = _FakeRedis(str(user_id))

    async def fake_get_redis():
        return redis

    monkeypatch.setattr(platform_services, "get_redis", fake_get_redis)
    monkeypatch.setattr(platform_settings, "jwt_secret_key", "test-secret-key-" + "x" * 32)

    service = AuthService(_FakeDB(user))

    rotated = await service.refresh_access_token("refresh-1")
    replayed = await service.refresh_access_token("refresh-1")

    assert rotated is not None
    assert rotated["username"] == "student-1"
    assert rotated["roles"] == ["student"]
    assert rotated["accessToken"]
    assert rotated["refreshToken"]
    assert rotated["expires"] > 0
    assert replayed is None
    assert len(redis.issued) == 1
    assert redis.issued[0][0] == f"auth:refresh:{rotated['refreshToken']}"
    assert redis.issued[0][1] == str(user_id)
    assert redis.issued[0][2] == platform_settings.refresh_token_days * 24 * 60 * 60
