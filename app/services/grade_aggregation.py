"""成绩聚合唯一模块（纯函数）。

上游教务成绩接口固定 ``xsfs=all``，一次返回该学生全部修读行（重修、补考各占一行）。
本模块把原始中文表头行规范化为 :class:`GradeRow`，并按两种口径聚合：

- ``max``（默认）：按 ``(课程编号, 开课学期)`` 分组，每组取最高分那行作为该课
  最终成绩；跨学期同课号的正常修读拆成多门课，补重/补考行跟随其「开课学期」
  归到原课程组；
- ``all``：每条修读行各算一条。

学校对账口径（两个账号实测）：

- 绩点 = ``max(0, (成绩 - 50) / 10)``；
- 等级制没有分数，用 ``绩点 * 10 + 50`` 折算成分数（优 4.5 -> 95、良 3.5 -> 85 ...），
  不维护标签表；
- 所修总学分 = 计入行的 Σ学分；
- 已获学分 = 通过行按「拆分后的课程」去重后的 Σ学分：max 的课程身份是分组键
  ``(课程号, 开课学期)``，all 用同一键去重；跨学期活动课每学期各计一次，
  同一门课同开课学期的补考/重修行只计一次；
- 平均学分绩点 = ``Σ(绩点 * 学分) / Σ学分``（学分加权）；
- 平均成绩 = ``Σ分数 / 计入行数``（按行算术平均，不按学分加权）；
- 缺考与缓考原始 ``成绩="0"``、``绩点="0"``、学分正常，两者都计入上述三个量；
- 判定态绝不默认及格：无法识别的成绩一律 ``passed=None`` / ``passReason="unknown"``；
- ``unresolved`` 在两种口径下都列出无法判定（``unknown``）的行；max 还列出整组尝试
  皆缺考/缓考的组。``unresolved`` 不等于「未计入分母」：all 下这些行仍计入三个量。

纯函数：不 import DB / Redis / HTTP / FastAPI。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

__all__ = ["CALIBERS", "GradeRow", "aggregate_grades", "classify_row", "normalize_row"]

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


def _classify(row: GradeRow) -> tuple[bool | None, str | None]:
    """判定 (passed, passReason)。

    - ``成绩标识`` 精确等于「缺考 / 缓考」→ 直接判定；
    - ``成绩标识`` 非空但不认识（作弊、免修、取消等）→ unknown，不扫描其它字段；
    - ``成绩标识`` 为空 → 只有「成绩」列整串等于「缺考 / 缓考」才认，
      否则继续按分数 / 绩点判定。
    永远不做子串扫描，课程名里的「缓考申请」不会误伤。
    """
    flag = (row.grade_flag or "").strip()
    if flag:
        if flag == _ABSENT_MARK:
            return False, "absent"
        if flag == _DEFERRED_MARK:
            return None, "deferred"
        return None, "unknown"
    score = (row.score_raw or "").strip()
    if score == _ABSENT_MARK:
        return False, "absent"
    if score == _DEFERRED_MARK:
        return None, "deferred"
    if row.score_value is not None:
        return row.score_value >= _PASS_SCORE, None
    if row.gpa_value is not None:
        return row.gpa_value > 0.0, None
    return None, "unknown"


def classify_row(row: GradeRow | Mapping[str, Any]) -> tuple[bool | None, str | None]:
    """公开的单行及格态判定：``(passed, passReason)``。

    无法判断时返回 ``(None, "unknown")``，不默认及格。
    """
    grade_row = row if isinstance(row, GradeRow) else normalize_row(row)
    return _classify(grade_row)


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
    course_key: Any


def _assign_course_keys(rows: Sequence[GradeRow]) -> list[Any]:
    """给每条修读行分配「课程身份」键；max 用它分组，all 用它去重。

    - 有课程号：``(课程号, 开课学期)``，跨学期正常修读自然拆开；
    - 开课学期为空、但有补重学期：不用补重学期另起一组，挂到同课程号已有的组；
      同号多组时挂到输入顺序中最近的前一组，没有已有组时用 ``(课程号, None)``；
    - 课程号缺失：每条行各自成组（维持原状）。
    """
    keys: list[Any] = []
    latest_key_by_code: dict[str, Any] = {}
    for index, row in enumerate(rows):
        code = row.course_code
        if code is None:
            keys.append(("__missing_course_code__", index))
            continue
        if row.row_semester is not None:
            key: Any = (code, row.row_semester)
        elif row.makeup_semester is not None:
            key = latest_key_by_code.get(code, (code, None))
        else:
            key = (code, None)
        latest_key_by_code[code] = key
        keys.append(key)
    return keys


def _row_payload(
    attempt: _Attempt,
    *,
    counted_in_denominator: bool,
) -> dict[str, Any]:
    """输出行 = 规范行 + rowOrdinal + countedInDenominator + passed + passReason。"""
    row = attempt.row
    return {
        "courseCode": row.course_code,
        "courseName": row.course_name,
        "credit": row.credit,
        "score": row.score_raw,
        "gpa": row.gpa_raw,
        "scoreValue": row.score_value,
        "gpaValue": row.gpa_value,
        "semester": row.row_semester,
        "makeupSemester": row.makeup_semester,
        "attemptType": row.attempt_type,
        "gradeFlag": row.grade_flag,
        # 输入行位置，仅作稳定标识（用于两次渲染顺序一致），不代表时序。
        "rowOrdinal": attempt.ordinal,
        "countedInDenominator": counted_in_denominator,
        "passed": attempt.passed,
        "passReason": attempt.pass_reason,
    }


def _add_unresolved(
    unresolved: list[dict[str, Any]],
    seen_ordinals: set[int],
    payloads: Sequence[dict[str, Any]],
) -> None:
    """按 rowOrdinal 去重后追加到 unresolved；payload 结构与 attempts 相同。"""
    for payload in payloads:
        ordinal = payload["rowOrdinal"]
        if ordinal in seen_ordinals:
            continue
        seen_ordinals.add(ordinal)
        unresolved.append(payload)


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
    # 所修总学分：计入行 Σ学分。无任何学分信息时 totalCredits / gpa 给 None，
    # 不给 0.0；averageScore 只依赖分数与行数，不受学分信息缺失影响。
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

    # 平均成绩 = Σ分数 / 计入行数，分母是行数不是学分，因此不受学分缺失影响。
    scores = [
        score
        for attempt in counted_attempts
        if (score := _effective_score(attempt.row)) is not None
    ]
    average_score: float | None = sum(scores) / len(scores) if scores else None

    # 已获学分：counted 行中 passed is True 的课，按「拆分后的课程」去重。
    # max 的计入行本就是一组一条；all 下同一 (课程号, 开课学期) 的多行只计一次。
    earned_credits = 0.0
    seen_course_keys: set[Any] = set()
    for attempt in counted_attempts:
        if attempt.passed is not True:
            continue
        if attempt.course_key in seen_course_keys:
            continue
        seen_course_keys.add(attempt.course_key)
        if attempt.row.credit is not None:
            earned_credits += attempt.row.credit

    # courseCount 始终是不同课程数（max / all 相同）；all 下 courses 按行展开，
    # len(courses) == countedRowCount，客户端不得把 courses.length 当门数。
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

    - ``attempts`` 一律按输入行序原样保留、不重排；每行带 ``rowOrdinal``（输入位置，
      仅作稳定标识，不代表时序）。
    - ``max``：一门「拆分后的课程」一个 course 条目，分组键为
      ``(课程号, 开课学期)``；跨学期同课号拆成多门课，补重/补考行按「开课学期」
      归组，``attempts`` 为该组全量尝试。
    - ``all``：一条修读行一个 course 条目，``attempts`` 只含该行自身，因此
      ``len(courses) == countedRowCount``（如 104 / 83），而 ``stats.courseCount``
      仍是不同课程数（如 72）——客户端不得拿 ``courses.length`` 当门数。
    - ``stats.unresolved`` 在两种口径下都列出 ``unknown`` 行，max 还列出整组尝试
      皆缺考 / 缓考的组；它不是「未计入分母」的同义词（all 下 unknown 行仍计入）。
    """
    if caliber not in CALIBERS:
        raise ValueError(f"caliber 必须是 {CALIBERS} 之一，收到 {caliber!r}")

    normalized_rows: list[GradeRow] = []
    for ordinal, raw in enumerate(rows):
        if isinstance(raw, GradeRow):
            row = raw
        elif isinstance(raw, Mapping):
            row = normalize_row(raw)
        else:
            raise TypeError(
                f"rows[{ordinal}] 必须是 GradeRow 或 Mapping，收到 {type(raw).__name__}"
            )
        normalized_rows.append(row)

    course_keys = _assign_course_keys(normalized_rows)
    attempts: list[_Attempt] = []
    for ordinal, (row, course_key) in enumerate(zip(normalized_rows, course_keys)):
        passed, pass_reason = _classify(row)
        attempts.append(
            _Attempt(
                row=row,
                ordinal=ordinal,
                passed=passed,
                pass_reason=pass_reason,
                course_key=course_key,
            )
        )

    # max 的分组（保持首次出现顺序）；all 在下面按行展开。
    group_order: list[Any] = []
    groups: dict[Any, list[int]] = {}
    if caliber == "max":
        for index, attempt in enumerate(attempts):
            key = attempt.course_key
            if key not in groups:
                groups[key] = []
                group_order.append(key)
            groups[key].append(index)

    courses: list[dict[str, Any]] = []
    counted_attempts: list[_Attempt] = []
    unresolved: list[dict[str, Any]] = []
    unresolved_ordinals: set[int] = set()
    # courseCount 始终表示不同课程数（max 按 (课程号, 开课学期) 分组；
    # 编号缺失的行各自算一门），不随口径变化；countedRowCount 才随口径变化。
    course_count = 0

    if caliber == "all":
        # all：每条修读行都是一门「课」，attempts 只放该行自身（长度 1）。
        course_count = len({attempt.course_key for attempt in attempts})
        for attempt in attempts:
            payload = _row_payload(attempt, counted_in_denominator=True)
            counted_attempts.append(attempt)
            # unresolved 只表示「无法判定」，与是否计入分母无关：
            # all 下 unknown 行仍计入三个量（countedInDenominator=True）。
            if attempt.pass_reason == "unknown":
                _add_unresolved(unresolved, unresolved_ordinals, [payload])
            courses.append(
                {
                    "courseCode": attempt.row.course_code,
                    "courseName": attempt.row.course_name,
                    "credit": attempt.row.credit,
                    "attemptCount": 1,
                    "counted": payload,
                    "attempts": [payload],
                }
            )
    else:
        # max：每个 (课程号, 开课学期) 一组，取最高分那行；整组都是缺考/缓考时
        # 不计入分母。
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
                # 整组皆缺考/缓考：max 下无法选出计入行，全部进 unresolved 且不计入分母。
                _add_unresolved(unresolved, unresolved_ordinals, payloads)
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
            # 未知判定态的行在 max 下也要列出；它们是否计入分母取决于是否被选中，
            # 与 unresolved 本身无关。
            _add_unresolved(
                unresolved,
                unresolved_ordinals,
                [
                    payloads[position]
                    for position, index in enumerate(indices)
                    if attempts[index].pass_reason == "unknown"
                ],
            )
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
