"""成绩聚合唯一模块（纯函数）。

上游教务成绩接口固定 ``xsfs=all``，一次返回该学生全部修读行（重修、补考各占一行）。
本模块把原始中文表头行规范化为 :class:`GradeRow`，并按两种口径聚合：

- ``max``（默认）：按课程编号分组，每组取最高分那行作为该课最终成绩；
- ``all``：每条修读行各算一条。

学校对账口径（两个账号实测）：

- 绩点 = ``max(0, (成绩 - 50) / 10)``；
- 等级制没有分数，用 ``绩点 * 10 + 50`` 折算成分数（优 4.5 -> 95、良 3.5 -> 85 ...），
  不维护标签表；
- 所修总学分 = 计入行的 Σ学分；
- 平均学分绩点 = ``Σ(绩点 * 学分) / Σ学分``（学分加权）；
- 平均成绩 = ``Σ分数 / 计入行数``（按行算术平均，不按学分加权）；
- 缺考与缓考原始 ``成绩="0"``、``绩点="0"``、学分正常，两者都计入上述三个量；
- 判定态绝不默认及格：无法识别的成绩一律 ``passed=None`` / ``passReason="unknown"``。

纯函数：不 import DB / Redis / HTTP / FastAPI。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

__all__ = ["CALIBERS", "GradeRow", "aggregate_grades", "normalize_row"]

CALIBERS = ("max", "all")

_COURSE_CODE_KEYS = ("课程号", "课程代码", "课程编码", "课程编号")
_COURSE_NAME_KEYS = ("课程名称", "课程名", "课程")
_CREDIT_KEYS = ("学分", "课程学分")
_SCORE_KEYS = ("成绩", "总评成绩", "最终成绩", "总成绩")
_GPA_KEYS = ("绩点", "GPA")
_ROW_SEMESTER_KEYS = ("开课学期",)
_MAKEUP_SEMESTER_KEYS = ("补重学期",)
_ATTEMPT_TYPE_KEYS = ("考试性质",)
_GRADE_FLAG_KEYS = ("成绩标识",)

_ABSENT_MARK = "缺考"
_DEFERRED_MARK = "缓考"
_PASS_SCORE = 60.0

_ABNORMAL_REASONS = ("absent", "deferred")


@dataclass(frozen=True, slots=True)
class GradeRow:
    """规范化后的单条修读行。解析不出的字段一律为 None，不猜、不默认 0。"""

    course_code: str | None
    course_name: str | None
    credit: float | None
    score_raw: str | None
    gpa_raw: str | None
    score_value: float | None
    gpa_value: float | None
    row_semester: str | None
    makeup_semester: str | None
    attempt_type: str | None
    grade_flag: str | None
    raw: Mapping[str, Any]


def _pick_text(raw: Mapping[str, Any], keys: Sequence[str]) -> str | None:
    """按给定顺序取第一个非空值，转成去空白字符串。"""
    for key in keys:
        value = raw.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _parse_number(value: Any) -> float | None:
    """把数值或数字字符串解析为 float；解析不出、非有限值返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            number = float(text)
        except (TypeError, ValueError):
            return None
    if not math.isfinite(number):
        return None
    return number


def normalize_row(raw: Mapping[str, Any]) -> GradeRow:
    """中文表头 -> 规范字段。"""
    score_raw = _pick_text(raw, _SCORE_KEYS)
    gpa_raw = _pick_text(raw, _GPA_KEYS)
    return GradeRow(
        course_code=_pick_text(raw, _COURSE_CODE_KEYS),
        course_name=_pick_text(raw, _COURSE_NAME_KEYS),
        credit=_parse_number(_pick_text(raw, _CREDIT_KEYS)),
        score_raw=score_raw,
        gpa_raw=gpa_raw,
        score_value=_parse_number(score_raw),
        gpa_value=_parse_number(gpa_raw),
        row_semester=_pick_text(raw, _ROW_SEMESTER_KEYS),
        makeup_semester=_pick_text(raw, _MAKEUP_SEMESTER_KEYS),
        attempt_type=_pick_text(raw, _ATTEMPT_TYPE_KEYS),
        grade_flag=_pick_text(raw, _GRADE_FLAG_KEYS),
        raw=raw,
    )


def _marker_text(row: GradeRow) -> str:
    """收集可能携带「缺考 / 缓考」标识的文本（含原始行，兼容未知列名）。"""
    parts = [row.grade_flag, row.attempt_type, row.score_raw, row.gpa_raw]
    parts.extend(str(value) for value in row.raw.values() if value is not None)
    return " ".join(part for part in parts if part)


def _classify(row: GradeRow) -> tuple[bool | None, str | None]:
    """判定 (passed, passReason)。任何无法识别的情况都不默认及格。"""
    marker_text = _marker_text(row)
    if _ABSENT_MARK in marker_text:
        return False, "absent"
    if _DEFERRED_MARK in marker_text:
        return None, "deferred"
    if row.score_value is not None:
        return row.score_value >= _PASS_SCORE, None
    if row.gpa_value is not None:
        return row.gpa_value > 0.0, None
    return None, "unknown"


def _effective_score(row: GradeRow) -> float | None:
    """用于取最高与算平均的「分数」：数值成绩优先，等级制用绩点折算。"""
    if row.score_value is not None:
        return row.score_value
    if row.gpa_value is not None:
        return row.gpa_value * 10.0 + 50.0
    return None


@dataclass(frozen=True, slots=True)
class _Attempt:
    row: GradeRow
    ordinal: int
    passed: bool | None
    pass_reason: str | None


def _group_key(attempt: _Attempt, index: int) -> Any:
    """同一课程编号为一组；编号缺失的行各自成组，避免误并。"""
    if attempt.row.course_code is not None:
        return attempt.row.course_code
    return ("__missing_course_code__", index)


def _row_payload(
    attempt: _Attempt,
    *,
    counted_in_denominator: bool,
) -> dict[str, Any]:
    """输出行 = 规范行 + rowOrdinal + countedInDenominator + passed + passReason。"""
    row = attempt.row
    return {
        "course_code": row.course_code,
        "course_name": row.course_name,
        "credit": row.credit,
        "score_raw": row.score_raw,
        "gpa_raw": row.gpa_raw,
        "score_value": row.score_value,
        "gpa_value": row.gpa_value,
        "row_semester": row.row_semester,
        "makeup_semester": row.makeup_semester,
        "attempt_type": row.attempt_type,
        "grade_flag": row.grade_flag,
        "raw": row.raw,
        # 输入行位置，仅作稳定标识（用于两次渲染顺序一致），不代表时序。
        "rowOrdinal": attempt.ordinal,
        "countedInDenominator": counted_in_denominator,
        "passed": attempt.passed,
        "passReason": attempt.pass_reason,
    }


def _pick_best(indices: Sequence[int], attempts: Sequence[_Attempt]) -> int:
    """在非缺考/缓考行里取比较值最高者；都缺比较值时取输入顺序第一条。"""
    best: int | None = None
    best_value: float | None = None
    for index in indices:
        attempt = attempts[index]
        if attempt.pass_reason in _ABNORMAL_REASONS:
            continue
        value = _effective_score(attempt.row)
        if value is None:
            continue
        if best_value is None or value > best_value:
            best = index
            best_value = value
    if best is not None:
        return best
    for index in indices:
        if attempts[index].pass_reason not in _ABNORMAL_REASONS:
            return index
    # 调用方保证组内并非全部缺考/缓考，正常不会走到这里。
    return indices[0]


def _stats(
    counted_attempts: Sequence[_Attempt],
    *,
    caliber: str,
    course_count: int,
    unresolved: list[dict[str, Any]],
) -> dict[str, Any]:
    # 所修总学分：计入行 Σ学分。无任何学分信息时三个量一律 None，不给 0.0。
    known_credits = [
        attempt.row.credit
        for attempt in counted_attempts
        if attempt.row.credit is not None
    ]
    has_credit_info = bool(known_credits)
    total_credits: float | None = sum(known_credits) if has_credit_info else None

    gpa: float | None = None
    if has_credit_info:
        weighted_sum = 0.0
        weight_sum = 0.0
        for attempt in counted_attempts:
            row = attempt.row
            if row.gpa_value is None or row.credit is None:
                continue
            weighted_sum += row.gpa_value * row.credit
            weight_sum += row.credit
        if weight_sum > 0:
            gpa = weighted_sum / weight_sum

    average_score: float | None = None
    if has_credit_info:
        scores = [
            score
            for attempt in counted_attempts
            if (score := _effective_score(attempt.row)) is not None
        ]
        if scores:
            average_score = sum(scores) / len(scores)

    # 已获学分：counted 行中 passed is True 的课，按课去重。
    earned_credits = 0.0
    seen_codes: set[str] = set()
    for attempt in counted_attempts:
        if attempt.passed is not True:
            continue
        code = attempt.row.course_code
        if code is not None:
            if code in seen_codes:
                continue
            seen_codes.add(code)
        if attempt.row.credit is not None:
            earned_credits += attempt.row.credit

    return {
        "caliber": caliber,
        "courseCount": course_count,
        "countedRowCount": len(counted_attempts),
        "totalCredits": total_credits,
        "earnedCredits": earned_credits,
        "gpa": gpa,
        "averageScore": average_score,
        "unresolved": unresolved,
    }


def aggregate_grades(
    rows: Sequence[GradeRow | Mapping[str, Any]],
    *,
    caliber: str,
) -> dict[str, Any]:
    """按 ``caliber`` 聚合成绩行。

    ``attempts`` 一律按输入行序原样保留，不重排；每行带 ``rowOrdinal``（输入位置）。
    """
    if caliber not in CALIBERS:
        raise ValueError(f"caliber 必须是 {CALIBERS} 之一，收到 {caliber!r}")

    attempts: list[_Attempt] = []
    for ordinal, raw in enumerate(rows):
        if isinstance(raw, GradeRow):
            row = raw
        elif isinstance(raw, Mapping):
            row = normalize_row(raw)
        else:
            raise TypeError(
                f"rows[{ordinal}] 必须是 GradeRow 或 Mapping，收到 {type(raw).__name__}"
            )
        passed, pass_reason = _classify(row)
        attempts.append(
            _Attempt(
                row=row,
                ordinal=ordinal,
                passed=passed,
                pass_reason=pass_reason,
            )
        )

    # max 的分组（保持首次出现顺序）；all 在下面按行展开。
    group_order: list[Any] = []
    groups: dict[Any, list[int]] = {}
    if caliber == "max":
        for index, attempt in enumerate(attempts):
            key = _group_key(attempt, index)
            if key not in groups:
                groups[key] = []
                group_order.append(key)
            groups[key].append(index)

    courses: list[dict[str, Any]] = []
    counted_attempts: list[_Attempt] = []
    unresolved: list[dict[str, Any]] = []
    # courseCount 始终表示不同课程数（按编号分组；编号缺失的行各自算一门），
    # 不随口径变化；countedRowCount 才随口径变化。
    course_count = 0

    if caliber == "all":
        # all：每条修读行都是一门「课」，attempts 仍给出同编号的全量尝试（输入序）。
        by_code: dict[Any, list[int]] = {}
        for index, attempt in enumerate(attempts):
            key = _group_key(attempt, index)
            by_code.setdefault(key, []).append(index)
        course_count = len(by_code)

        payloads_by_code: dict[Any, list[dict[str, Any]]] = {}
        for key, indices in by_code.items():
            payloads_by_code[key] = [
                _row_payload(attempts[index], counted_in_denominator=True)
                for index in indices
            ]

        for index, attempt in enumerate(attempts):
            key = _group_key(attempt, index)
            indices = by_code[key]
            payloads = payloads_by_code[key]
            counted_payload = payloads[indices.index(index)]
            counted_attempts.append(attempt)
            courses.append(
                {
                    "courseCode": attempt.row.course_code,
                    "courseName": attempt.row.course_name,
                    "credit": attempt.row.credit,
                    "attemptCount": len(indices),
                    "counted": counted_payload,
                    "attempts": payloads,
                }
            )
    else:
        # max：每个课程编号一组，取最高分那行；整组都是缺考/缓考时不计入分母。
        course_count = len(group_order)
        for key in group_order:
            indices = groups[key]
            all_abnormal = all(
                attempts[index].pass_reason in _ABNORMAL_REASONS
                for index in indices
            )
            if all_abnormal:
                payloads = [
                    _row_payload(attempts[index], counted_in_denominator=False)
                    for index in indices
                ]
                unresolved.extend(payloads)
                courses.append(
                    {
                        "courseCode": attempts[indices[0]].row.course_code,
                        "courseName": attempts[indices[0]].row.course_name,
                        "credit": attempts[indices[0]].row.credit,
                        "attemptCount": len(indices),
                        "counted": None,
                        "attempts": payloads,
                    }
                )
                continue

            counted_index = _pick_best(indices, attempts)
            counted_attempt = attempts[counted_index]
            counted_attempts.append(counted_attempt)
            payloads = [
                _row_payload(
                    attempts[index],
                    counted_in_denominator=(index == counted_index),
                )
                for index in indices
            ]
            counted_payload = payloads[indices.index(counted_index)]
            courses.append(
                {
                    "courseCode": counted_attempt.row.course_code,
                    "courseName": counted_attempt.row.course_name,
                    "credit": counted_attempt.row.credit,
                    "attemptCount": len(indices),
                    "counted": counted_payload,
                    "attempts": payloads,
                }
            )

    return {
        "caliber": caliber,
        "courses": courses,
        "stats": _stats(
            counted_attempts,
            caliber=caliber,
            course_count=course_count,
            unresolved=unresolved,
        ),
    }
