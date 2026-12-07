"""``AcademicRepo._extract_grade_fields`` 的纯函数单测（不连 DB/Redis）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.repositories.academic_repo import AcademicRepo


def _extract(row: dict[str, Any]) -> dict[str, Any]:
    return AcademicRepo._extract_grade_fields(row)


def test_extract_all_enumerated_fields() -> None:
    fields = _extract(
        {
            "开课学期": "2024-2025-1",
            "课程编号": "C1",
            "课程名称": "课程一",
            "学分": "3.5",
            "成绩": "88",
            "成绩标识": "",
            "绩点": "3.8",
            "补重学期": "2024-2025-2",
            "考试性质": "重修",
        }
    )

    assert fields == {
        "course_code": "C1",
        "course_name": "课程一",
        "credit": "3.5",
        "score": "88",
        "gpa": "3.8",
        "score_value": 88.0,
        "gpa_value": 3.8,
        "row_semester": "2024-2025-1",
        "makeup_semester": "2024-2025-2",
        "attempt_type": "重修",
        "grade_flag": None,
    }


def test_extract_accepts_alternative_headers_and_strips() -> None:
    fields = _extract(
        {
            "课程代码": "  C2  ",
            "课程名": "课程二",
            "课程学分": "2",
            "总评成绩": " 90 ",
            "GPA": "4.0",
            "成绩标识": " 缺考 ",
        }
    )

    assert fields["course_code"] == "C2"
    assert fields["course_name"] == "课程二"
    assert fields["credit"] == "2"
    assert fields["score"] == "90"
    assert fields["score_value"] == 90.0
    assert fields["gpa"] == "4.0"
    assert fields["gpa_value"] == 4.0
    assert fields["grade_flag"] == "缺考"


@pytest.mark.parametrize(
    ("raw_score", "expected"),
    [
        ("88", 88.0),
        ("88.5", 88.5),
        (" 60 ", 60.0),
        ("0", 0.0),
        ("优", None),
        ("良", None),
        ("95分", None),
        ("", None),
        ("   ", None),
        ("nan", None),
        ("inf", None),
    ],
)
def test_score_value_parses_or_stays_none(raw_score: str, expected: float | None) -> None:
    fields = _extract({"成绩": raw_score})

    assert fields["score"] == (raw_score.strip() or None)
    assert fields["score_value"] == expected


def test_missing_or_blank_fields_are_none() -> None:
    fields = _extract({})

    assert fields == {
        "course_code": None,
        "course_name": None,
        "credit": None,
        "score": None,
        "gpa": None,
        "score_value": None,
        "gpa_value": None,
        "row_semester": None,
        "makeup_semester": None,
        "attempt_type": None,
        "grade_flag": None,
    }
