"""platform 学生详情与成绩聚合收敛的离线单测。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.platform.repo import PlatformRepo, _grade_raw_row
from app.platform.services import _analysis_stats
from app.repositories.academic_repo import AcademicRepo
from app.services.grade_aggregation import aggregate_grades, classify_row
from app.services.academic_service import _build_grades_response


class _Scalars:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _Scalars:
        return _Scalars(self._rows)


class _FakeDB:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    async def execute(self, stmt: Any) -> _Result:
        return _Result(self._rows)


def _make_grade(raw: dict[str, Any], *, semester: str = "2024-2025-1") -> SimpleNamespace:
    fields = AcademicRepo._extract_grade_fields(raw)
    return SimpleNamespace(student_id="S1", semester=semester, raw_json=raw, **fields)


def _make_repo(rows: list[Any]) -> PlatformRepo:
    repo = PlatformRepo(db=_FakeDB(rows))  # type: ignore[arg-type]

    async def fake_get_user(account: str) -> None:
        return None

    repo.get_user_by_username = fake_get_user  # type: ignore[method-assign]
    return repo


def _make_user() -> SimpleNamespace:
    return SimpleNamespace(
        student_id="S1",
        name="测试学生",
        class_name="1班",
        major="计算机",
        enrollment_year="2023",
        college="某学院",
    )


def _row(
    code: str,
    name: str,
    credit: str,
    score: str,
    gpa: str,
    *,
    flag: str = "",
    semester: str = "2024-2025-1",
) -> dict[str, Any]:
    return {
        "开课学期": semester,
        "课程编号": code,
        "课程名称": name,
        "学分": credit,
        "成绩": score,
        "成绩标识": flag,
        "绩点": gpa,
        "补重学期": "",
        "考试性质": "正常考试",
    }


SAMPLE_ROWS = [
    _row("MATH1", "高等数学", "3", "71", "2.1"),
    _row("CS1", "程序设计", "2", "88", "3.8"),
    _row("PE1", "体育", "1", "60", "1.0", semester="2023-2024-1"),
]


@pytest.mark.anyio
async def test_student_detail_statistics_match_aggregate_max() -> None:
    repo = _make_repo([_make_grade(row) for row in SAMPLE_ROWS])
    stats = aggregate_grades(SAMPLE_ROWS, caliber="max")["stats"]

    detail = await repo._build_student_detail(_make_user())
    statistics = detail["statistics"]

    # 平台旧字段 totalCredits 必须映射到“已获学分”，不是 aggregate 的所修总学分。
    assert statistics["totalCredits"] == stats["earnedCredits"]
    for key, value in stats.items():
        if key == "totalCredits":
            continue
        assert statistics[key] == value


@pytest.mark.anyio
async def test_student_detail_empty_grades_give_none_not_zero() -> None:
    repo = _make_repo([])

    detail = await repo._build_student_detail(_make_user())
    statistics = detail["statistics"]

    assert statistics["totalCredits"] is None
    assert statistics["gpa"] is None
    assert statistics["averageScore"] is None
    assert statistics["courseCount"] == 0
    assert statistics["countedRowCount"] == 0


@pytest.mark.anyio
async def test_student_detail_tolerates_legacy_numeric_key_raw_json() -> None:
    # 旧解析器缺列时按列序号落库；按上游表头顺序还原后仍应能统计。
    legacy = {
        "0": "1",
        "1": "2023-2024-1",
        "2": "MATH1",
        "3": "高等数学",
        "4": "82",
        "5": "",
        "6": "3",
        "7": "48",
        "8": "3.2",
        "9": "",
        "10": "考试",
        "11": "正常考试",
    }
    grade = _make_grade(legacy)
    # 旧行没有语义列，_extract_grade_fields 也只能给 None。
    assert grade.score is None and grade.gpa is None and grade.credit is None

    repo = _make_repo([grade])
    detail = await repo._build_student_detail(_make_user())

    statistics = detail["statistics"]
    assert statistics["courseCount"] == 1
    assert statistics["totalCredits"] == 3.0
    assert statistics["gpa"] == pytest.approx(3.2)
    assert statistics["averageScore"] == 82.0
    [item] = detail["grades"]
    assert item["courseName"] == "高等数学"
    assert item["isPassed"] is True
    assert item["passReason"] is None


@pytest.mark.anyio
async def test_student_detail_is_passed_keeps_three_states() -> None:
    rows = [
        _row("C1", "缺考课", "1", "0", "0", flag="缺考"),
        _row("C2", "缓考课", "1", "0", "0", flag="缓考"),
        _row("C3", "未知标识课", "1", "0", "0", flag="作弊"),
        _row("C4", "正常课", "1", "80", "3.0"),
    ]
    repo = _make_repo([_make_grade(row) for row in rows])

    detail = await repo._build_student_detail(_make_user())
    by_code = {item["courseCode"]: item for item in detail["grades"]}

    # 明确保留三态：缺考 False，缓考/未知 None；不再默认及格。
    assert by_code["C1"]["isPassed"] is False
    assert by_code["C1"]["passReason"] == "absent"
    assert by_code["C2"]["isPassed"] is None
    assert by_code["C2"]["passReason"] == "deferred"
    assert by_code["C3"]["isPassed"] is None
    assert by_code["C3"]["passReason"] == "unknown"
    assert by_code["C4"]["isPassed"] is True
    assert by_code["C4"]["passReason"] is None

    assert classify_row({"成绩": "", "成绩标识": "作弊"}) == (None, "unknown")


def test_analysis_stats_uses_row_arithmetic_average_not_credit_weighted() -> None:
    rows = [
        _row("A", "一分课", "1", "100", "5.0"),
        _row("B", "四分课", "4", "60", "1.0"),
    ]

    stats = _analysis_stats(aggregate_grades(rows, caliber="max"))

    # 旧实现是 (100*1 + 60*4) / 5 = 68；新口径按行算术平均 = 80。
    assert stats["averageScore"] == 80.0
    assert stats["gpa"] == (5.0 * 1 + 1.0 * 4) / 5
    assert stats["items"]
    assert "avg" not in stats and "avgGpa" not in stats and "count" not in stats


@pytest.mark.anyio
async def test_platform_detail_and_academic_response_share_three_numbers() -> None:
    repo = _make_repo([_make_grade(row) for row in SAMPLE_ROWS])
    detail = await repo._build_student_detail(_make_user())
    platform_stats = detail["statistics"]

    academic = _build_grades_response(
        payload={
            "success": True,
            "headers": ["课程名称"],
            "rows": SAMPLE_ROWS,
            "row_count": len(SAMPLE_ROWS),
            "malformed_rows": 0,
        },
        caliber="max",
        semester="",
        cached=False,
    )
    academic_stats = academic["stats"]

    assert platform_stats["averageScore"] == academic_stats["averageScore"]
    assert platform_stats["gpa"] == academic_stats["gpa"]
    assert platform_stats["totalCredits"] == academic_stats["earnedCredits"]
