"""成绩响应组装、口径下发与回退路径的单测（全部离线）。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app.api.academic import router as academic_router
from app.services.academic_service import (
    AcademicService,
    _build_grades_response,
    _failure_status,
    get_academic_service,
)

FIXTURES = Path(__file__).with_name("fixtures")

EXPECTATIONS: dict[str, dict[str, dict[str, float]]] = {
    "grades_account1_all.json": {
        "all": {
            "courseCount": 72,
            "countedRowCount": 104,
            "totalCredits": 239.5,
            "earnedCredits": 122.5,
            "averageScore": 55.6635,
            "gpa": 1.2708,
        },
        "max": {
            "courseCount": 72,
            "countedRowCount": 72,
            "totalCredits": 149.5,
            "earnedCredits": 122.5,
            "averageScore": 72.9028,
            "gpa": 2.0358,
        },
    },
    "grades_account2_all.json": {
        "all": {
            "courseCount": 72,
            "countedRowCount": 83,
            "totalCredits": 181.5,
            "earnedCredits": 149.5,
            "averageScore": 70.8554,
            "gpa": 2.33,
        },
        "max": {
            "courseCount": 72,
            "countedRowCount": 72,
            "totalCredits": 149.5,
            "earnedCredits": 149.5,
            "averageScore": 80.2917,
            "gpa": 2.8288,
        },
    },
}


def _load_rows(filename: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / filename).read_text(encoding="utf-8"))


def _payload(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "success": True,
        "headers": ["开课学期", "课程编号", "课程名称", "学分", "成绩", "绩点"],
        "rows": rows,
        "html_sample": "<html>sample</html>",
        "row_count": len(rows),
        "malformed_rows": 0,
    }


@pytest.mark.parametrize("filename", sorted(EXPECTATIONS))
@pytest.mark.parametrize("caliber", ("max", "all"))
def test_build_grades_response_from_real_fixture(filename: str, caliber: str) -> None:
    rows = _load_rows(filename)
    payload = _payload(rows)

    result = _build_grades_response(
        payload=payload,
        caliber=caliber,
        semester="2024-2025-1",
        cached=False,
    )

    expected = EXPECTATIONS[filename][caliber]
    stats = result["stats"]
    assert result["success"] is True
    assert result["caliber"] == caliber
    assert result["semester"] == "2024-2025-1"
    assert result["rows"] == rows
    assert result["headers"] == payload["headers"]
    assert result["html_sample"] == payload["html_sample"]
    assert result["row_count"] == len(rows)
    assert result["malformed_rows"] == 0
    assert result["legacyRowsCaliber"] == "all"
    assert stats["courseCount"] == expected["courseCount"]
    assert stats["countedRowCount"] == expected["countedRowCount"]
    assert stats["totalCredits"] == expected["totalCredits"]
    assert stats["earnedCredits"] == expected["earnedCredits"]
    assert abs(stats["averageScore"] - expected["averageScore"]) < 0.01
    assert abs(stats["gpa"] - expected["gpa"]) < 0.01
    assert len(result["courses"]) == (
        stats["courseCount"] if caliber == "max" else stats["countedRowCount"]
    )
    assert result["cached"] is False
    assert result["fallback"] is False
    assert "fallback_reason" not in result


def test_rows_and_headers_are_identical_across_calibers() -> None:
    rows = _load_rows("grades_account1_all.json")
    payload = _payload(rows)

    max_response = _build_grades_response(payload=payload, caliber="max", semester="", cached=False)
    all_response = _build_grades_response(payload=payload, caliber="all", semester="", cached=False)

    assert max_response["rows"] == all_response["rows"]
    assert max_response["headers"] == all_response["headers"]
    # 逐字相同：序列化后也必须一致，rows 不随口径裁剪/重排。
    assert json.dumps(max_response["rows"], ensure_ascii=False, sort_keys=True) == json.dumps(
        all_response["rows"], ensure_ascii=False, sort_keys=True
    )
    assert max_response["stats"]["countedRowCount"] == 72
    assert all_response["stats"]["countedRowCount"] == 104


def test_cached_path_uses_same_assembly_as_fresh_path() -> None:
    payload = _payload(_load_rows("grades_account2_all.json"))

    fresh = _build_grades_response(payload=payload, caliber="max", semester="", cached=False)
    cached = _build_grades_response(payload=payload, caliber="max", semester="", cached=True)

    assert cached.pop("cached") is True
    assert fresh.pop("cached") is False
    assert cached == fresh


def test_fallback_builder_keeps_cached_rows_and_reason() -> None:
    rows = _load_rows("grades_account1_all.json")
    payload = _payload(rows)

    result = _build_grades_response(
        payload=payload,
        caliber="all",
        semester="",
        cached=True,
        fallback=True,
        fallback_reason="UPSTREAM_ERROR",
    )

    assert result["success"] is True
    assert result["cached"] is True
    assert result["fallback"] is True
    assert result["fallback_reason"] == "UPSTREAM_ERROR"
    assert result["rows"] == rows
    assert result["stats"]["countedRowCount"] == 104


class _FakeRepo:
    def __init__(self, cached: dict[str, Any] | None) -> None:
        self._cached = cached

    async def get_cached_me(self, student_id: str) -> dict[str, Any] | None:
        return self._cached

    async def get_cached_semesters(self, student_id: str) -> dict[str, Any] | None:
        return self._cached

    async def get_cached_grades(self, student_id: str, semester: str) -> dict[str, Any] | None:
        return self._cached

    async def get_cached_schedule(self, student_id: str, xnxq: str) -> dict[str, Any] | None:
        return self._cached

    async def save_me(self, **kwargs: Any) -> None:
        raise AssertionError("fallback 路径不应写库/写缓存")

    async def save_semesters(self, **kwargs: Any) -> None:
        raise AssertionError("fallback 路径不应写库/写缓存")

    async def save_grades(self, **kwargs: Any) -> None:
        raise AssertionError("fallback 路径不应写库/写缓存")

    async def save_schedule(self, **kwargs: Any) -> None:
        raise AssertionError("fallback 路径不应写库/写缓存")


class _FakeClient:
    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result

    async def fetch_me(self, *, cookies: dict[str, str], request_id: str | None = None) -> dict[str, Any]:
        return self._result

    async def fetch_semesters(
        self,
        *,
        cookies: dict[str, str],
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return self._result

    async def fetch_grades(
        self,
        *,
        cookies: dict[str, str],
        semester: str,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return self._result

    async def fetch_schedule(
        self,
        *,
        cookies: dict[str, str],
        xnxq: str = "",
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return self._result


def _make_service(cached: dict[str, Any] | None, upstream: dict[str, Any]) -> AcademicService:
    service = AcademicService(db=None)  # type: ignore[arg-type]

    async def fake_require_session(session_id: str) -> SimpleNamespace:
        return SimpleNamespace(username="S1", cookies={})

    service._require_session = fake_require_session  # type: ignore[method-assign]
    service.repo = _FakeRepo(cached)  # type: ignore[assignment]
    service.client = _FakeClient(upstream)  # type: ignore[assignment]
    return service


def _upstream_failure() -> dict[str, Any]:
    return {
        "success": False,
        "status_code": 500,
        "location": None,
        "reason": "UPSTREAM_ERROR",
        "rows": [],
        "headers": [],
        "html_sample": "<html>500</html>",
        "row_count": 0,
        "malformed_rows": 0,
    }


@pytest.mark.anyio
async def test_fallback_with_cache_does_not_overwrite_success_or_rows() -> None:
    rows = _load_rows("grades_account1_all.json")
    cached_payload = _payload(rows)
    service = _make_service(cached_payload, _upstream_failure())

    # refresh=True 才会跳过第一道缓存读取，走「上游失败 → 回退缓存」分支。
    result = await service.grades(session_id="sid", semester="", caliber="all", refresh=True)

    assert result["success"] is True
    assert result["cached"] is True
    assert result["fallback"] is True
    assert result["fallback_reason"] == "UPSTREAM_ERROR"
    assert result["rows"] == rows
    assert result["stats"]["countedRowCount"] == 104
    # 旧 bug 会把上游失败结果的 success=False / 空 rows 展开覆盖缓存响应。
    assert result.get("status_code") is None
    assert "reason" not in result


def test_grades_response_key_contract() -> None:
    result = _build_grades_response(
        payload=_payload([]),
        caliber="max",
        semester="2024-2025-1",
        cached=False,
    )

    assert set(result) == {
        "success",
        "caliber",
        "semester",
        "headers",
        "rows",
        "html_sample",
        "row_count",
        "malformed_rows",
        "legacyRowsCaliber",
        "courses",
        "stats",
        "cached",
        "fallback",
    }
    assert set(result["stats"]) == {
        "caliber",
        "courseCount",
        "countedRowCount",
        "totalCredits",
        "earnedCredits",
        "gpa",
        "averageScore",
        "unresolved",
    }


def test_failure_status_mapping() -> None:
    assert _failure_status("SESSION_EXPIRED") == 401
    assert _failure_status("UPSTREAM_ERROR") == 502
    assert _failure_status("UNRECOGNIZED_PAGE") == 502
    assert _failure_status(None) == 502


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("reason", "status_code"),
    [
        ("SESSION_EXPIRED", 401),
        ("UPSTREAM_ERROR", 502),
        ("UNRECOGNIZED_PAGE", 502),
    ],
)
async def test_upstream_failure_without_cache_uses_mapped_status(
    reason: str, status_code: int
) -> None:
    upstream = _upstream_failure()
    upstream["reason"] = reason
    service = _make_service(None, upstream)

    with pytest.raises(HTTPException) as exc_info:
        await service.grades(session_id="sid", semester="", caliber="max")

    assert exc_info.value.status_code == status_code
    assert exc_info.value.detail["reason"] == reason


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("method", "cached_payload"),
    [
        ("semesters", {"success": True, "semesters": ["2024-2025-1"]}),
        ("schedule", {"success": True, "courses": [{"name": "高等数学"}]}),
    ],
)
async def test_other_fallbacks_do_not_expand_upstream_failure(
    method: str, cached_payload: dict[str, Any]
) -> None:
    service = _make_service(cached_payload, _upstream_failure())

    result = await getattr(service, method)(session_id="sid", refresh=True)

    assert result["success"] is True
    assert result["cached"] is True
    assert result["fallback"] is True
    assert result["fallback_reason"] == "UPSTREAM_ERROR"
    assert "reason" not in result
    assert "status_code" not in result
    for key, value in cached_payload.items():
        assert result[key] == value


@pytest.mark.anyio
@pytest.mark.parametrize("method", ["semesters", "schedule"])
async def test_other_upstream_failure_without_cache_is_502(method: str) -> None:
    service = _make_service(None, _upstream_failure())

    with pytest.raises(HTTPException) as exc_info:
        await getattr(service, method)(session_id="sid")

    assert exc_info.value.status_code == 502


class _FakeApiService:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def grades(
        self,
        *,
        session_id: str,
        semester: str = "",
        caliber: str = "max",
        request_id: str | None = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(caliber)
        return {"success": True, "caliber": caliber}


@pytest.mark.anyio
async def test_route_caliber_default_accepts_only_max_and_all() -> None:
    fake = _FakeApiService()
    test_app = FastAPI()
    test_app.include_router(academic_router)
    test_app.dependency_overrides[get_academic_service] = lambda: fake

    transport = httpx.ASGITransport(app=test_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        invalid = await client.get(
            "/api/academic/grades",
            headers={"X-Academic-Session": "sid"},
            params={"caliber": "avg"},
        )
        assert invalid.status_code == 422
        assert fake.calls == []

        for caliber in ("max", "all"):
            response = await client.get(
                "/api/academic/grades",
                headers={"X-Academic-Session": "sid"},
                params={"caliber": caliber},
            )
            assert response.status_code == 200
            assert response.json()["caliber"] == caliber

        default = await client.get(
            "/api/academic/grades",
            headers={"X-Academic-Session": "sid"},
        )
        assert default.status_code == 200
        assert default.json()["caliber"] == "max"
