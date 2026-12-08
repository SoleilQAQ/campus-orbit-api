"""成绩聚合唯一模块的单测。

真实学生成绩 fixture 只放在 ``app/tests/fixtures/``：不得复制到文档或示例，
仓库开源或对外前必须换成脱敏或合成数据。
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any, Mapping

import pytest

from app.services.grade_aggregation import (
    CALIBERS,
    GradeRow,
    aggregate_grades,
    normalize_row,
)

FIXTURES = Path(__file__).with_name("fixtures")


def _row(
    code: str | None,
    name: str | None,
    credit: Any,
    score: Any,
    gpa: Any,
    *,
    semester: str | None = "2024-2025-1",
    makeup: str | None = "",
    attempt: str | None = "正常考试",
    flag: str | None = "",
) -> dict[str, Any]:
    """构造一条中文表头的上游行。"""
    return {
        "开课学期": semester,
        "课程编号": code,
        "课程名称": name,
        "学分": credit,
        "成绩": score,
        "成绩标识": flag,
        "绩点": gpa,
        "补重学期": makeup,
        "考试性质": attempt,
    }


def _entries(result: dict[str, Any], code: str) -> list[dict[str, Any]]:
    return [entry for entry in result["courses"] if entry["courseCode"] == code]


def _counted_by_code(result: dict[str, Any]) -> dict[str, Any]:
    return {
        entry["courseCode"]: entry["counted"]
        for entry in result["courses"]
        if entry["counted"] is not None
    }


# ---------------------------------------------------------------------------
# 小用例
# ---------------------------------------------------------------------------


def test_case1_same_code_takes_highest_and_all_counts_every_row() -> None:
    rows = [
        _row("MATH1001", "高等数学I", "3", "35", "0"),
        _row("MATH1001", "高等数学I", "3", "15", "0"),
        _row("MATH1001", "高等数学I", "3", "71", "2.1"),
    ]

    result = aggregate_grades(rows, caliber="max")
    assert result["caliber"] == "max"
    assert result["stats"]["courseCount"] == 1
    assert result["stats"]["countedRowCount"] == 1

    [entry] = _entries(result, "MATH1001")
    assert entry["attemptCount"] == 3
    assert entry["credit"] == 3.0
    counted = entry["counted"]
    assert counted is not None
    assert "raw" not in counted
    assert counted["scoreValue"] == 71.0
    assert counted["gpaValue"] == pytest.approx(2.1)
    assert counted["credit"] == 3.0
    assert counted["passed"] is True
    assert counted["passReason"] is None
    assert counted["countedInDenominator"] is True
    assert [attempt["rowOrdinal"] for attempt in entry["attempts"]] == [0, 1, 2]

    stats = result["stats"]
    assert stats["totalCredits"] == 3.0
    assert stats["gpa"] == pytest.approx(2.1)
    assert stats["averageScore"] == pytest.approx(71.0)

    all_result = aggregate_grades(rows, caliber="all")
    all_stats = all_result["stats"]
    # courseCount 始终是不同课程数；all 口径多出来的是 countedRowCount。
    assert all_stats["courseCount"] == 1
    assert all_stats["countedRowCount"] == 3
    assert all_stats["totalCredits"] == 9.0
    assert all_stats["gpa"] == pytest.approx((0 + 0 + 2.1) / 3)
    assert all_stats["averageScore"] == pytest.approx((35 + 15 + 71) / 3)
    assert [entry["counted"]["rowOrdinal"] for entry in all_result["courses"]] == [0, 1, 2]
    assert all((entry["counted"]["countedInDenominator"] is True) for entry in all_result["courses"])
    # all 口径下每条课程条目的 attempts 只放该行自身。
    assert all(entry["attemptCount"] == 1 and len(entry["attempts"]) == 1 for entry in all_result["courses"])


def test_case2_zero_scores_are_absent_and_max_takes_60() -> None:
    rows = [
        _row("CS2001", "面向对象C++", "3", "50", "0"),
        _row("CS2001", "面向对象C++", "3", "0", "0", flag="缺考", attempt="重修"),
        _row("CS2001", "面向对象C++", "3", "0", "0", flag="缺考", attempt="重修"),
        _row("CS2001", "面向对象C++", "3", "60", "1.0", attempt="补考"),
    ]

    result = aggregate_grades(rows, caliber="max")
    [entry] = _entries(result, "CS2001")
    counted = entry["counted"]
    assert counted is not None
    assert counted["scoreValue"] == 60.0
    assert counted["passed"] is True
    assert counted["rowOrdinal"] == 3

    attempts = {attempt["rowOrdinal"]: attempt for attempt in entry["attempts"]}
    assert attempts[0]["passed"] is False
    assert attempts[0]["passReason"] is None
    for ordinal in (1, 2):
        assert attempts[ordinal]["scoreValue"] == 0.0
        assert attempts[ordinal]["passed"] is False
        assert attempts[ordinal]["passReason"] == "absent"
        assert attempts[ordinal]["countedInDenominator"] is False
    assert attempts[3]["countedInDenominator"] is True

    all_result = aggregate_grades(rows, caliber="all")
    assert all(entry["attemptCount"] == 1 and len(entry["attempts"]) == 1 for entry in all_result["courses"])
    all_attempts = {attempt["rowOrdinal"]: attempt for entry in all_result["courses"] for attempt in entry["attempts"]}
    assert len(all_attempts) == 4
    for ordinal in (1, 2):
        assert all_attempts[ordinal]["passed"] is False
        assert all_attempts[ordinal]["passReason"] == "absent"
        assert all_attempts[ordinal]["countedInDenominator"] is True
    assert all_result["stats"]["countedRowCount"] == 4
    assert all_result["stats"]["totalCredits"] == 12.0
    assert all_result["stats"]["gpa"] == pytest.approx(0.25)
    assert all_result["stats"]["averageScore"] == pytest.approx(27.5)


def test_case3_grade_labels_use_gpa_without_label_table() -> None:
    rows = [
        _row("PE1001", "等级制课", "1", "优", "4.5", semester="2024-2025-1"),
        _row("PE1001", "等级制课", "1", "良", "3.5", semester="2024-2025-2"),
        _row("PE1001", "等级制课", "1", "良", "3.5", semester="2025-2026-1"),
        _row("PE1001", "等级制课", "1", "中", "2.5", semester="2025-2026-2"),
    ]

    result = aggregate_grades(rows, caliber="max")
    entries = _entries(result, "PE1001")
    # 同课号跨学期正常修读拆成四门课，每组各自取该学期的行。
    assert [entry["counted"]["semester"] for entry in entries] == [
        "2024-2025-1",
        "2024-2025-2",
        "2025-2026-1",
        "2025-2026-2",
    ]
    assert [entry["counted"]["score"] for entry in entries] == ["优", "良", "良", "中"]
    assert all(entry["counted"]["scoreValue"] is None for entry in entries)
    assert [entry["counted"]["gpaValue"] for entry in entries] == pytest.approx(
        [4.5, 3.5, 3.5, 2.5]
    )
    assert all(entry["counted"]["passed"] is True for entry in entries)
    assert all(entry["counted"]["passReason"] is None for entry in entries)
    # 95 来自 4.5 * 10 + 50，不查任何标签表。
    assert result["stats"]["courseCount"] == 4
    assert result["stats"]["countedRowCount"] == 4
    assert result["stats"]["averageScore"] == pytest.approx((95 + 85 + 85 + 75) / 4)
    assert result["stats"]["gpa"] == pytest.approx((4.5 + 3.5 + 3.5 + 2.5) / 4)
    assert result["stats"]["totalCredits"] == 4.0

    all_result = aggregate_grades(rows, caliber="all")
    assert all_result["stats"]["countedRowCount"] == 4
    assert all_result["stats"]["totalCredits"] == 4.0
    assert all_result["stats"]["gpa"] == pytest.approx((4.5 + 3.5 + 3.5 + 2.5) / 4)
    assert all_result["stats"]["averageScore"] == pytest.approx((95 + 85 + 85 + 75) / 4)


def test_case4_deferred_row_counts_in_all_caliber() -> None:
    rows = [
        _row("PHYS1", "大学物理", "3", "0", "0", flag="缓考"),
    ]

    all_result = aggregate_grades(rows, caliber="all")
    [entry] = _entries(all_result, "PHYS1")
    counted = entry["counted"]
    assert counted is not None
    assert counted["passed"] is None
    assert counted["passReason"] == "deferred"
    assert counted["countedInDenominator"] is True
    stats = all_result["stats"]
    assert stats["countedRowCount"] == 1
    assert stats["totalCredits"] == 3.0
    assert stats["gpa"] == pytest.approx(0.0)
    assert stats["averageScore"] == pytest.approx(0.0)
    assert stats["earnedCredits"] == 0.0

    max_result = aggregate_grades(rows, caliber="max")
    [max_entry] = _entries(max_result, "PHYS1")
    assert max_entry["counted"] is None
    assert max_result["stats"]["countedRowCount"] == 0
    assert max_result["stats"]["totalCredits"] is None
    assert max_result["stats"]["gpa"] is None
    assert max_result["stats"]["averageScore"] is None
    assert len(max_result["stats"]["unresolved"]) == 1


def test_case5_cross_semester_repeats_split_by_semester_and_keep_input_order() -> None:
    rows = [
        _row("PE2001", "晨训", "1", "良", "3.5", semester="2023-2024-1", makeup="", attempt="正常考试"),
        _row("PE2002", "读书活动I", "1", "良", "3.5", semester="2023-2024-1", makeup="", attempt="正常考试"),
        _row("PE2001", "晨训", "1", "优", "4.5", semester="2023-2024-2", makeup="", attempt="正常考试"),
        _row("PE2003", "读书活动II", "1", "中", "2.5", semester="2023-2024-1", makeup="", attempt="正常考试"),
        _row("PE2001", "晨训", "1", "中", "2.5", semester="2024-2025-1", makeup="", attempt="正常考试"),
        _row("PE2002", "读书活动I", "1", "优", "4.5", semester="2023-2024-2", makeup="", attempt="正常考试"),
        _row("PE2001", "晨训", "1", "合格", "4.0", semester="2024-2025-2", makeup="", attempt="正常考试"),
        _row("PE2003", "读书活动II", "1", "良", "3.5", semester="2023-2024-2", makeup="", attempt="正常考试"),
    ]

    result = aggregate_grades(rows, caliber="max")
    # 同课号跨学期正常修读按 (课程号, 开课学期) 拆开：晨训 4 组、两个读书活动各 2 组。
    assert result["stats"]["courseCount"] == 8
    assert result["stats"]["countedRowCount"] == 8
    assert result["stats"]["totalCredits"] == 8.0
    # 已获学分的去重单位是拆分后的课程，每学期各计一次。
    assert result["stats"]["earnedCredits"] == 8.0

    morning = _entries(result, "PE2001")
    assert [entry["counted"]["semester"] for entry in morning] == [
        "2023-2024-1",
        "2023-2024-2",
        "2024-2025-1",
        "2024-2025-2",
    ]
    assert [entry["counted"]["rowOrdinal"] for entry in morning] == [0, 2, 4, 6]
    assert [entry["counted"]["gpaValue"] for entry in morning] == pytest.approx(
        [3.5, 4.5, 2.5, 4.0]
    )
    assert all(entry["attemptCount"] == 1 for entry in morning)

    reading1 = _entries(result, "PE2002")
    assert [entry["counted"]["semester"] for entry in reading1] == [
        "2023-2024-1",
        "2023-2024-2",
    ]
    assert [entry["counted"]["rowOrdinal"] for entry in reading1] == [1, 5]

    reading2 = _entries(result, "PE2003")
    assert [entry["counted"]["semester"] for entry in reading2] == [
        "2023-2024-1",
        "2023-2024-2",
    ]
    assert [entry["counted"]["rowOrdinal"] for entry in reading2] == [3, 7]

    # 课程条目顺序仍按组首次出现顺序。
    assert [
        (entry["courseCode"], entry["counted"]["semester"]) for entry in result["courses"]
    ] == [
        ("PE2001", "2023-2024-1"),
        ("PE2002", "2023-2024-1"),
        ("PE2001", "2023-2024-2"),
        ("PE2003", "2023-2024-1"),
        ("PE2001", "2024-2025-1"),
        ("PE2002", "2023-2024-2"),
        ("PE2001", "2024-2025-2"),
        ("PE2003", "2023-2024-2"),
    ]

    # all 口径：每条按行条目 attempts 只含自身，按输入序排列（稳定标识），不推断时序。
    all_result = aggregate_grades(rows, caliber="all")
    assert all_result["stats"]["courseCount"] == 8
    assert all_result["stats"]["countedRowCount"] == 8
    assert all_result["stats"]["earnedCredits"] == 8.0
    assert [entry["counted"]["rowOrdinal"] for entry in all_result["courses"]] == list(range(8))
    for entry in all_result["courses"]:
        assert entry["attemptCount"] == 1
        assert [attempt["rowOrdinal"] for attempt in entry["attempts"]] == [
            entry["counted"]["rowOrdinal"]
        ]
    assert [entry["counted"]["rowOrdinal"] for entry in _entries(all_result, "PE2001")] == [0, 2, 4, 6]
    assert [entry["counted"]["rowOrdinal"] for entry in _entries(all_result, "PE2002")] == [1, 5]
    assert [entry["counted"]["rowOrdinal"] for entry in _entries(all_result, "PE2003")] == [3, 7]


def test_retake_rows_follow_original_offering_semester() -> None:
    rows = [
        _row("06110032", "大学英语IV", "2", "23", "0", semester="2024-2025-2"),
        _row(
            "06110032",
            "大学英语IV",
            "2",
            "0",
            "0",
            semester="2024-2025-2",
            makeup="2025-2026-1",
            attempt="补考一",
            flag="缺考",
        ),
        _row("05110038", "算法分析与设计", "2.5", "47", "0", semester="2025-2026-1"),
        _row(
            "05110038",
            "算法分析与设计",
            "2.5",
            "0",
            "0",
            semester="2025-2026-1",
            makeup="2025-2026-2",
            attempt="补考一",
            flag="缺考",
        ),
    ]

    result = aggregate_grades(rows, caliber="max")
    assert result["stats"]["courseCount"] == 2
    assert result["stats"]["countedRowCount"] == 2

    [english] = _entries(result, "06110032")
    assert english["attemptCount"] == 2
    assert [attempt["rowOrdinal"] for attempt in english["attempts"]] == [0, 1]
    assert english["counted"]["rowOrdinal"] == 0
    assert english["counted"]["semester"] == "2024-2025-2"
    # 补考行仍属于原开课学期，不按补重学期另立一组。
    assert english["attempts"][1]["semester"] == "2024-2025-2"
    assert english["attempts"][1]["makeupSemester"] == "2025-2026-1"

    [algorithm] = _entries(result, "05110038")
    assert algorithm["attemptCount"] == 2
    assert algorithm["counted"]["rowOrdinal"] == 2
    assert algorithm["counted"]["semester"] == "2025-2026-1"
    assert algorithm["attempts"][1]["semester"] == "2025-2026-1"
    assert algorithm["attempts"][1]["makeupSemester"] == "2025-2026-2"

    assert len(result["courses"]) == 2


def test_empty_row_semester_with_makeup_attaches_to_same_code_group() -> None:
    rows = [
        _row("E1", "唯一组", "2", "70", "2.0", semester="2024-2025-1"),
        _row("E1", "唯一组", "2", "80", "3.0", semester="", makeup="2025-2026-1", attempt="补考一"),
        _row("E2", "多组课", "1", "60", "1.0", semester="2023-2024-1"),
        _row("E2", "多组课", "1", "70", "2.0", semester="2024-2025-1"),
        _row("E2", "多组课", "1", "90", "4.0", semester="", makeup="2025-2026-2", attempt="补考一"),
        _row("E3", "无前组", "1", "80", "3.0", semester="", makeup="2024-2025-2", attempt="补考一"),
    ]

    result = aggregate_grades(rows, caliber="max")
    assert result["stats"]["courseCount"] == 4
    assert result["stats"]["countedRowCount"] == 4

    # 同课程号只有一组：挂到该组。
    [single] = _entries(result, "E1")
    assert [attempt["rowOrdinal"] for attempt in single["attempts"]] == [0, 1]
    assert single["counted"]["rowOrdinal"] == 1
    assert single["attempts"][1]["semester"] is None

    # 同课程号多组：挂到输入顺序中最近的前一组（2024-2025-1），不是更早的组。
    multiple = _entries(result, "E2")
    assert [
        [attempt["rowOrdinal"] for attempt in entry["attempts"]] for entry in multiple
    ] == [[2], [3, 4]]
    assert [entry["attempts"][0]["semester"] for entry in multiple] == [
        "2023-2024-1",
        "2024-2025-1",
    ]
    assert multiple[1]["attempts"][1]["semester"] is None
    assert multiple[1]["counted"]["rowOrdinal"] == 4

    # 没有同号已有组时自成一门，但不按补重学期另立课程身份。
    [orphan] = _entries(result, "E3")
    assert orphan["attemptCount"] == 1
    assert orphan["counted"]["semester"] is None
    assert orphan["counted"]["makeupSemester"] == "2024-2025-2"

    # courseCount 不因补重学期增加：E1 一组、E2 两组、E3 一组。
    assert len(result["courses"]) == 4

    # all 口径的课程身份与 max 一致：E1 两行同组、E2 后两行同组。
    all_result = aggregate_grades(rows, caliber="all")
    assert all_result["stats"]["courseCount"] == 4
    assert all_result["stats"]["countedRowCount"] == 6


def test_earned_credits_dedup_by_split_course_not_course_code() -> None:
    rows = [
        _row("R1", "补重课", "3", "80", "3.0", semester="2024-2025-1"),
        _row(
            "R1",
            "补重课",
            "3",
            "85",
            "3.5",
            semester="2024-2025-1",
            makeup="2024-2025-2",
            attempt="重修一",
        ),
        _row(
            "R1",
            "补重课",
            "3",
            "90",
            "4.0",
            semester="2024-2025-1",
            makeup="2025-2026-1",
            attempt="补考一",
        ),
        _row("ACT", "活动课", "0.5", "优", "4.5", semester="2024-2025-1"),
        _row("ACT", "活动课", "0.5", "良", "3.5", semester="2024-2025-2"),
    ]

    max_result = aggregate_grades(rows, caliber="max")
    assert max_result["stats"]["courseCount"] == 3
    # 同开课学期的补重行仍只计一次；跨学期活动课每学期各计一次。
    assert max_result["stats"]["earnedCredits"] == pytest.approx(3.0 + 0.5 + 0.5)
    assert max_result["stats"]["totalCredits"] == pytest.approx(3.0 + 0.5 + 0.5)

    all_result = aggregate_grades(rows, caliber="all")
    assert all_result["stats"]["countedRowCount"] == 5
    assert all_result["stats"]["totalCredits"] == pytest.approx(3.0 * 3 + 0.5 + 0.5)
    # all 的已获学分同样按 (课程号, 开课学期) 去重。
    assert all_result["stats"]["earnedCredits"] == pytest.approx(3.0 + 0.5 + 0.5)


def test_missing_course_code_rows_keep_one_group_each() -> None:
    rows = [
        _row(None, "无编号课一", "1", "80", "3.0", semester="2024-2025-1"),
        _row(None, "无编号课一", "1", "90", "4.0", semester="2024-2025-1"),
        _row(None, "无编号课二", "1", "70", "2.0", semester="2024-2025-2"),
    ]

    max_result = aggregate_grades(rows, caliber="max")
    assert max_result["stats"]["courseCount"] == 3
    assert max_result["stats"]["countedRowCount"] == 3
    assert all(entry["attemptCount"] == 1 for entry in max_result["courses"])
    assert max_result["stats"]["earnedCredits"] == 3.0

    all_result = aggregate_grades(rows, caliber="all")
    assert all_result["stats"]["courseCount"] == 3
    assert all_result["stats"]["countedRowCount"] == 3
    assert all_result["stats"]["earnedCredits"] == 3.0


def test_case6_all_attempts_absent_or_deferred_are_unresolved_in_max() -> None:
    rows = [
        _row("FAIL1", "全缺考课", "3", "0", "0", flag="缺考"),
        _row("FAIL1", "全缺考课", "2", "0", "0", flag="缺考"),
        _row("MIX1", "缺缓混合课", "1", "0", "0", flag="缺考"),
        _row("MIX1", "缺缓混合课", "1", "0", "0", flag="缓考"),
        _row("OK1", "正常课", "4", "80", "3.0"),
    ]

    result = aggregate_grades(rows, caliber="max")
    assert result["stats"]["courseCount"] == 3
    assert result["stats"]["countedRowCount"] == 1
    assert result["stats"]["totalCredits"] == 4.0
    assert result["stats"]["gpa"] == pytest.approx(3.0)
    assert result["stats"]["averageScore"] == pytest.approx(80.0)
    assert result["stats"]["earnedCredits"] == 4.0

    for code in ("FAIL1", "MIX1"):
        [entry] = _entries(result, code)
        assert entry["counted"] is None
        assert all(attempt["countedInDenominator"] is False for attempt in entry["attempts"])

    unresolved = result["stats"]["unresolved"]
    assert {row["rowOrdinal"] for row in unresolved} == {0, 1, 2, 3}
    assert all(row["countedInDenominator"] is False for row in unresolved)
    assert all(row["passReason"] in ("absent", "deferred") for row in unresolved)

    # all 口径下缺考/缓考已被判定，不再进 unresolved，且仍计入三个量。
    all_result = aggregate_grades(rows, caliber="all")
    assert all_result["stats"]["countedRowCount"] == 5
    assert all_result["stats"]["unresolved"] == []
    assert all(entry["counted"]["countedInDenominator"] is True for entry in all_result["courses"])


def test_case7_empty_or_unrecognized_scores_are_unknown_never_passed() -> None:
    rows = [
        _row("U1", "空成绩", "2", "", ""),
        _row("U2", "无法识别", "2", "A+", ""),
        # 没有绩点时也不查标签表：绝不默认及格。
        _row("U3", "等级无绩点", "2", "优", ""),
    ]

    all_result = aggregate_grades(rows, caliber="all")
    for entry in all_result["courses"]:
        counted = entry["counted"]
        assert counted is not None
        assert counted["passed"] is None
        assert counted["passReason"] == "unknown"
        assert counted["countedInDenominator"] is True
    stats = all_result["stats"]
    assert stats["countedRowCount"] == 3
    assert stats["totalCredits"] == 6.0
    assert stats["gpa"] is None
    assert stats["averageScore"] is None
    assert stats["earnedCredits"] == 0.0
    # unresolved 在 all 下也要列出 unknown 行；它们仍然计入三个量。
    assert {row["rowOrdinal"] for row in stats["unresolved"]} == {0, 1, 2}
    assert all(row["countedInDenominator"] is True for row in stats["unresolved"])
    attempts_by_ordinal = {
        entry["attempts"][0]["rowOrdinal"]: entry["attempts"][0]
        for entry in all_result["courses"]
    }
    for row in stats["unresolved"]:
        assert "raw" not in row
        assert row == attempts_by_ordinal[row["rowOrdinal"]]

    max_result = aggregate_grades(rows, caliber="max")
    assert all(entry["counted"] is not None for entry in max_result["courses"])
    assert all(entry["counted"]["passReason"] == "unknown" for entry in max_result["courses"])
    assert max_result["stats"]["earnedCredits"] == 0.0
    assert {row["rowOrdinal"] for row in max_result["stats"]["unresolved"]} == {0, 1, 2}
    assert all(
        row["countedInDenominator"] is True
        for row in max_result["stats"]["unresolved"]
    )


def test_course_name_with_deferred_substring_does_not_change_verdict() -> None:
    rows = [_row("REG1", "缓考申请流程", "2", "80", "3.0")]
    for caliber in CALIBERS:
        result = aggregate_grades(rows, caliber=caliber)
        [entry] = _entries(result, "REG1")
        counted = entry["counted"]
        assert counted is not None
        assert counted["passed"] is True
        assert counted["passReason"] is None
        assert result["stats"]["unresolved"] == []


def test_unrecognized_grade_flag_is_unknown_in_both_calibers() -> None:
    rows = [_row("BAD1", "某课", "2", "0", "0", flag="作弊")]
    for caliber in CALIBERS:
        result = aggregate_grades(rows, caliber=caliber)
        [entry] = _entries(result, "BAD1")
        counted = entry["counted"]
        assert counted is not None
        assert counted["scoreValue"] == 0.0
        assert counted["passed"] is None
        assert counted["passReason"] == "unknown"
        assert counted["countedInDenominator"] is True
        unresolved = result["stats"]["unresolved"]
        assert len(unresolved) == 1
        assert unresolved[0]["rowOrdinal"] == 0
        assert unresolved[0]["passReason"] == "unknown"


def test_score_column_exact_marker_without_grade_flag() -> None:
    rows = [
        _row("M1", "缺考在成绩列", "2", "缺考", ""),
        _row("M2", "缓考在成绩列", "2", "缓考", ""),
    ]
    result = aggregate_grades(rows, caliber="all")
    counted = {entry["courseCode"]: entry["counted"] for entry in result["courses"]}
    assert counted["M1"]["passed"] is False
    assert counted["M1"]["passReason"] == "absent"
    assert counted["M2"]["passed"] is None
    assert counted["M2"]["passReason"] == "deferred"
    assert result["stats"]["unresolved"] == []


def test_case8a_empty_input_gives_none_not_zero() -> None:
    for caliber in CALIBERS:
        result = aggregate_grades([], caliber=caliber)
        assert result["courses"] == []
        stats = result["stats"]
        assert stats["courseCount"] == 0
        assert stats["countedRowCount"] == 0
        assert stats["totalCredits"] is None
        assert stats["gpa"] is None
        assert stats["averageScore"] is None
        assert stats["unresolved"] == []
        assert stats["earnedCredits"] == 0.0


def test_case8b_no_credit_still_averages_by_rows() -> None:
    no_credit_rows = [
        _row("N1", "无学分课一", "", "80", "3.0"),
        _row("N2", "无学分课二", "N/A", "90", "4.0"),
    ]
    for caliber in CALIBERS:
        result = aggregate_grades(no_credit_rows, caliber=caliber)
        stats = result["stats"]
        assert stats["countedRowCount"] == 2
        assert stats["totalCredits"] is None
        assert stats["gpa"] is None
        # 平均成绩的分母是计入行数，与学分无关。
        assert stats["averageScore"] == pytest.approx((80 + 90) / 2)
        assert stats["earnedCredits"] == 0.0


# ---------------------------------------------------------------------------
# 朴素参考实现 + 差分测试
# ---------------------------------------------------------------------------


def _ref_classify(row: GradeRow) -> tuple[bool | None, str | None]:
    flag = (row.grade_flag or "").strip()
    if flag:
        if flag == "缺考":
            return False, "absent"
        if flag == "缓考":
            return None, "deferred"
        return None, "unknown"
    score = (row.score_raw or "").strip()
    if score == "缺考":
        return False, "absent"
    if score == "缓考":
        return None, "deferred"
    if row.score_value is not None:
        return row.score_value >= 60.0, None
    if row.gpa_value is not None:
        return row.gpa_value > 0.0, None
    return None, "unknown"


def _ref_effective_score(row: GradeRow) -> float | None:
    if row.score_value is not None:
        return row.score_value
    if row.gpa_value is not None:
        return row.gpa_value * 10.0 + 50.0
    return None


def _ref_course_keys(rows: list[GradeRow]) -> list[Any]:
    """参考实现的课程身份：max 的分组键，all 的去重键。"""
    keys: list[Any] = []
    latest: dict[str, Any] = {}
    for index, row in enumerate(rows):
        code = row.course_code
        if code is None:
            keys.append(("missing", index))
            continue
        if row.row_semester is not None:
            key: Any = (code, row.row_semester)
        elif row.makeup_semester is not None:
            key = latest.get(code, (code, None))
        else:
            key = (code, None)
        latest[code] = key
        keys.append(key)
    return keys


def _reference_aggregate(rows: list[Mapping[str, Any]], *, caliber: str) -> dict[str, Any]:
    """按定义直接循环累加的参考实现，用来和模块做差分。"""
    states: list[tuple[GradeRow, bool | None, str | None]] = []
    for raw in rows:
        row = normalize_row(raw)
        passed, reason = _ref_classify(row)
        states.append((row, passed, reason))

    course_keys = _ref_course_keys([row for row, _, _ in states])

    unresolved_count = 0
    if caliber == "all":
        counted_indices = list(range(len(states)))
        course_count = len(set(course_keys))
        unresolved_count = sum(1 for _, _, reason in states if reason == "unknown")
    else:
        order: list[Any] = []
        groups: dict[Any, list[int]] = {}
        for index in range(len(states)):
            key = course_keys[index]
            if key not in groups:
                order.append(key)
                groups[key] = []
            groups[key].append(index)

        counted_indices = []
        for key in order:
            indices = groups[key]
            if all(states[index][2] in ("absent", "deferred") for index in indices):
                unresolved_count += len(indices)
                continue
            unresolved_count += sum(
                1 for index in indices if states[index][2] == "unknown"
            )
            eligible = [
                index
                for index in indices
                if states[index][2] not in ("absent", "deferred")
            ]
            valued = [
                (index, _ref_effective_score(states[index][0]))
                for index in eligible
            ]
            valued = [(index, value) for index, value in valued if value is not None]
            if valued:
                best_index, best_value = valued[0]
                for index, value in valued[1:]:
                    if value > best_value:
                        best_index, best_value = index, value
                counted_indices.append(best_index)
            else:
                counted_indices.append(eligible[0])
        course_count = len(order)

    counted = [states[index] for index in counted_indices]
    known_credits = [row.credit for row, _, _ in counted if row.credit is not None]
    has_credit_info = bool(known_credits)
    total_credits = sum(known_credits) if has_credit_info else None

    gpa = None
    if has_credit_info:
        weighted = sum(
            row.gpa_value * row.credit
            for row, _, _ in counted
            if row.gpa_value is not None and row.credit is not None
        )
        weight = sum(
            row.credit
            for row, _, _ in counted
            if row.gpa_value is not None and row.credit is not None
        )
        if weight > 0:
            gpa = weighted / weight

    scores = [
        score
        for row, _, _ in counted
        if (score := _ref_effective_score(row)) is not None
    ]
    average_score = sum(scores) / len(scores) if scores else None

    earned_credits = 0.0
    seen_course_keys: set[Any] = set()
    for index in counted_indices:
        row, passed, _ = states[index]
        if passed is not True:
            continue
        key = course_keys[index]
        if key in seen_course_keys:
            continue
        seen_course_keys.add(key)
        if row.credit is not None:
            earned_credits += row.credit

    return {
        "courseCount": course_count,
        "countedRowCount": len(counted),
        "totalCredits": total_credits,
        "earnedCredits": earned_credits,
        "gpa": gpa,
        "averageScore": average_score,
        "unresolvedCount": unresolved_count,
        "countedOrdinals": sorted(counted_indices),
    }


def _synthetic_rows() -> list[dict[str, Any]]:
    rnd = random.Random(20260101)
    codes = [f"SYN{index:03d}" for index in range(12)]
    grade_labels = [("优", 4.5), ("良", 3.5), ("中", 2.5), ("合格", 4.0)]
    credits = ["0.5", "1", "1.5", "2", "2.5", "3", "4", ""]
    rows: list[dict[str, Any]] = []
    for _ in range(60):
        code = rnd.choice(codes)
        kind = rnd.choices(
            ["numeric", "grade", "grade_no_gpa", "absent", "deferred", "unknown"],
            weights=[6, 2, 1, 1, 1, 1],
        )[0]
        raw: dict[str, Any] = {
            "开课学期": rnd.choice(["2023-2024-1", "2023-2024-2", "2024-2025-1"]),
            "课程编号": code,
            "课程名称": f"合成课程{code[-3:]}",
            "成绩标识": "",
            "学分": rnd.choice(credits),
            "补重学期": rnd.choice(["", "2024-2025-2"]),
            "考试性质": rnd.choice(["正常考试", "重修", "补考"]),
        }
        if kind == "numeric":
            score = rnd.randint(0, 100)
            raw["成绩"] = str(score)
            raw["绩点"] = f"{max(0.0, round((score - 50) / 10, 1)):g}"
        elif kind == "grade":
            label, gpa_value = rnd.choice(grade_labels)
            raw["成绩"] = label
            raw["绩点"] = f"{gpa_value:g}"
        elif kind == "grade_no_gpa":
            raw["成绩"] = rnd.choice([label for label, _ in grade_labels])
            raw["绩点"] = ""
        elif kind == "absent":
            raw["成绩"] = "0"
            raw["绩点"] = "0"
            raw["成绩标识"] = "缺考"
        elif kind == "deferred":
            raw["成绩"] = "0"
            raw["绩点"] = "0"
            raw["成绩标识"] = "缓考"
        else:
            raw["成绩"] = rnd.choice(["", "P", "N/A"])
            raw["绩点"] = ""
        rows.append(raw)
    return rows


@pytest.mark.parametrize("caliber", CALIBERS)
def test_case9_differential_against_naive_reference(caliber: str) -> None:
    rows = _synthetic_rows()
    result = aggregate_grades(rows, caliber=caliber)
    reference = _reference_aggregate(rows, caliber=caliber)
    stats = result["stats"]

    assert stats["courseCount"] == reference["courseCount"]
    assert stats["countedRowCount"] == reference["countedRowCount"]
    assert stats["earnedCredits"] == pytest.approx(reference["earnedCredits"], abs=1e-9)
    for key in ("totalCredits", "gpa", "averageScore"):
        expected = reference[key]
        if expected is None:
            assert stats[key] is None, key
        else:
            assert stats[key] == pytest.approx(expected, abs=1e-9), key

    assert len(stats["unresolved"]) == reference["unresolvedCount"]
    if caliber == "max":
        counted_ordinals = sorted(
            entry["counted"]["rowOrdinal"]
            for entry in result["courses"]
            if entry["counted"] is not None
        )
        assert counted_ordinals == reference["countedOrdinals"]

    for entry in result["courses"]:
        ordinals = [attempt["rowOrdinal"] for attempt in entry["attempts"]]
        assert ordinals == sorted(ordinals)
        assert entry["attemptCount"] == len(entry["attempts"])
        if caliber == "all":
            assert entry["attemptCount"] == 1
            assert entry["attempts"][0]["rowOrdinal"] == entry["counted"]["rowOrdinal"]
        if entry["counted"] is not None:
            assert entry["counted"]["rowOrdinal"] in {
                attempt["rowOrdinal"] for attempt in entry["attempts"]
            }


def test_case10_max_derived_from_full_set_matches_direct_max() -> None:
    rows = _synthetic_rows()
    direct = aggregate_grades(rows, caliber="max")

    max_rows = [
        rows[entry["counted"]["rowOrdinal"]]
        for entry in direct["courses"]
        if entry["counted"] is not None
    ]
    derived = aggregate_grades(max_rows, caliber="max")

    direct_stats = direct["stats"]
    derived_stats = derived["stats"]
    assert derived_stats["countedRowCount"] == direct_stats["countedRowCount"]
    assert derived_stats["totalCredits"] == direct_stats["totalCredits"]
    assert derived_stats["earnedCredits"] == pytest.approx(direct_stats["earnedCredits"])
    for key in ("gpa", "averageScore"):
        if direct_stats[key] is None:
            assert derived_stats[key] is None, key
        else:
            assert derived_stats[key] == pytest.approx(direct_stats[key]), key
    assert _counted_by_code(derived).keys() == _counted_by_code(direct).keys()
    for code, counted in _counted_by_code(derived).items():
        original = _counted_by_code(direct)[code]
        assert counted["scoreValue"] == original["scoreValue"]
        assert counted["gpaValue"] == original["gpaValue"]


# ---------------------------------------------------------------------------
# 真实 fixture（用例 11 / 12）
# ---------------------------------------------------------------------------

FIXTURE_EXPECTATIONS: dict[str, dict[str, dict[str, float]]] = {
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


@pytest.mark.parametrize("filename", sorted(FIXTURE_EXPECTATIONS))
@pytest.mark.parametrize("caliber", CALIBERS)
def test_case11_12_real_account_fixture(filename: str, caliber: str) -> None:
    path = FIXTURES / filename
    if not path.exists():
        pytest.skip("缺真实行数据 fixture：等 owner 提供两账号的 all 行 dump")

    rows = json.loads(path.read_text(encoding="utf-8"))
    result = aggregate_grades(rows, caliber=caliber)
    expected = FIXTURE_EXPECTATIONS[filename][caliber]
    stats = result["stats"]

    assert stats["courseCount"] == expected["courseCount"]
    assert stats["countedRowCount"] == expected["countedRowCount"]
    assert stats["totalCredits"] == expected["totalCredits"]
    assert stats["earnedCredits"] == expected["earnedCredits"]
    assert abs(stats["averageScore"] - expected["averageScore"]) < 0.01
    assert abs(stats["gpa"] - expected["gpa"]) < 0.01

    if caliber == "all":
        # all 口径：一条修读行一个条目，attempts 只含自身；
        # len(courses) == countedRowCount，不等于 courseCount（门数）。
        assert len(result["courses"]) == stats["countedRowCount"]
        assert all(entry["attemptCount"] == 1 and len(entry["attempts"]) == 1 for entry in result["courses"])
    else:
        # max 口径：一门拆分后的课程一个条目，attempts 为该组全量尝试。
        assert len(result["courses"]) == stats["courseCount"]
        assert all(entry["attemptCount"] == len(entry["attempts"]) for entry in result["courses"])

    if caliber == "max":
        assert stats["unresolved"] == []
        assert all(entry["counted"] is not None for entry in result["courses"])
        for entry in result["courses"]:
            counted = entry["counted"]
            # 真实数据里缺考 / 缓考不会进 max 视图。
            assert counted["passReason"] not in ("absent", "deferred")
            assert not (counted["gradeFlag"] or "").strip()


# ---------------------------------------------------------------------------
# 规范化与口径校验
# ---------------------------------------------------------------------------


def test_normalize_row_picks_columns_and_never_defaults() -> None:
    row = normalize_row(
        {
            "课程号": "C1",
            "课程名称": "课程一",
            "学分": "3.5",
            "成绩": "88",
            "绩点": "3.8",
            "开课学期": "2024-2025-1",
            "补重学期": "2024-2025-2",
            "考试性质": "重修",
            "成绩标识": "",
        }
    )
    assert row.course_code == "C1"
    assert row.course_name == "课程一"
    assert row.credit == pytest.approx(3.5)
    assert row.score_value == pytest.approx(88.0)
    assert row.gpa_value == pytest.approx(3.8)
    assert row.row_semester == "2024-2025-1"
    assert row.makeup_semester == "2024-2025-2"
    assert row.attempt_type == "重修"
    assert row.grade_flag is None

    sparse = normalize_row({"课程名": "  ", "学分": "N/A", "成绩": "优"})
    assert sparse.course_code is None
    assert sparse.course_name is None
    assert sparse.credit is None
    assert sparse.score_raw == "优"
    assert sparse.score_value is None
    assert sparse.gpa_value is None

    result = aggregate_grades([row], caliber="max")
    assert result["stats"]["countedRowCount"] == 1
    assert result["stats"]["totalCredits"] == pytest.approx(3.5)


def test_invalid_caliber_raises_value_error() -> None:
    with pytest.raises(ValueError):
        aggregate_grades([], caliber="best")
    with pytest.raises(ValueError):
        aggregate_grades([], caliber="")
