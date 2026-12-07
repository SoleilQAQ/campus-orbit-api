"""成绩抓取的上游失败路径单测。

全部离线：monkeypatch ``fetch_html``，不建立任何网络连接。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.clients.academic_client import AcademicClient

HEADERS = ["序号", "开课学期", "课程编号", "课程名称", "成绩"]

NORMAL_ROWS = [
    ["1", "2024-2025-1", "MATH1001", "高等数学I", "71"],
    ["2", "2024-2025-1", "CS2001", "面向对象C++", "60"],
    ["3", "2023-2024-2", "PE1001", "晨训", "优"],
]


def _table_html(headers: list[str], rows: list[list[str]]) -> str:
    head = "".join(f"<th>{cell}</th>" for cell in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return (
        "<html><body>"
        f'<table id="dataList"><tr>{head}</tr>{body}</table>'
        "</body></html>"
    )


def _patch_fetch_html(
    monkeypatch: pytest.MonkeyPatch,
    client: AcademicClient,
    *,
    status: int = 200,
    location: str | None = None,
    html: str = "",
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def fake_fetch_html(
        path: str,
        *,
        cookies: dict[str, str],
        method: str = "GET",
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        request_id: str | None = None,
        content_type_form: bool = False,
    ) -> tuple[int, str | None, str]:
        calls.append(
            {
                "path": path,
                "method": method,
                "params": params,
                "data": data,
                "content_type_form": content_type_form,
            }
        )
        return status, location, html

    monkeypatch.setattr(client, "fetch_html", fake_fetch_html)
    return calls


def _assert_no_numeric_keys(row: dict[str, str]) -> None:
    assert "0" not in row
    assert "1" not in row


@pytest.mark.anyio
async def test_grades_normal_rows_are_mapped_by_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    client = AcademicClient()
    calls = _patch_fetch_html(monkeypatch, client, html=_table_html(HEADERS, NORMAL_ROWS))

    result = await client.fetch_grades(cookies={"JSESSIONID": "fake"}, semester="")

    assert result["success"] is True
    assert result["status_code"] == 200
    assert result["headers"] == HEADERS
    assert result["row_count"] == 3
    assert result["malformed_rows"] == 0
    assert len(result["rows"]) == 3
    for row in result["rows"]:
        assert set(row) == set(HEADERS)
        _assert_no_numeric_keys(row)
    assert result["rows"][0]["课程名称"] == "高等数学I"
    assert result["rows"][2]["成绩"] == "优"

    # 请求形状保持不变：POST + xsfs=all。
    assert calls[0]["path"] == "/jsxsd/kscj/cjcx_list"
    assert calls[0]["method"] == "POST"
    assert calls[0]["data"]["xsfs"] == "all"
    assert calls[0]["content_type_form"] is True


@pytest.mark.anyio
async def test_grades_fewer_columns_fill_empty_and_count_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = AcademicClient()
    body = [
        NORMAL_ROWS[0],
        ["4", "2024-2025-2", "PHYS1"],  # 比表头少 2 列
    ]
    _patch_fetch_html(monkeypatch, client, html=_table_html(HEADERS, body))

    result = await client.fetch_grades(cookies={}, semester="")

    assert result["success"] is True
    assert result["row_count"] == 2
    assert result["malformed_rows"] == 1
    short_row = result["rows"][1]
    assert set(short_row) == set(HEADERS)
    _assert_no_numeric_keys(short_row)
    assert short_row["课程编号"] == "PHYS1"
    assert short_row["课程名称"] == ""
    assert short_row["成绩"] == ""


@pytest.mark.anyio
async def test_grades_extra_columns_are_ignored_and_count_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = AcademicClient()
    body = [
        NORMAL_ROWS[0],
        ["5", "2024-2025-2", "X1", "多列课", "88", "EXTRA", "MORE"],  # 多 2 列
    ]
    _patch_fetch_html(monkeypatch, client, html=_table_html(HEADERS, body))

    result = await client.fetch_grades(cookies={}, semester="")

    assert result["success"] is True
    assert result["row_count"] == 2
    assert result["malformed_rows"] == 1
    long_row = result["rows"][1]
    assert set(long_row) == set(HEADERS)
    _assert_no_numeric_keys(long_row)
    assert long_row["成绩"] == "88"
    assert "EXTRA" not in long_row.values()
    assert "MORE" not in long_row.values()


@pytest.mark.anyio
async def test_grades_http_500_is_upstream_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = AcademicClient()
    _patch_fetch_html(
        monkeypatch,
        client,
        status=500,
        html="<html><body><h1>500 Internal Server Error</h1></body></html>",
    )

    result = await client.fetch_grades(cookies={}, semester="")

    assert result["success"] is False
    assert result["status_code"] == 500
    assert result["reason"] == "UPSTREAM_ERROR"
    assert result["rows"] == []
    assert result["headers"] == []
    assert result["row_count"] == 0
    assert result["malformed_rows"] == 0


@pytest.mark.anyio
async def test_grades_page_without_datalist_is_unrecognized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = AcademicClient()
    _patch_fetch_html(
        monkeypatch,
        client,
        status=200,
        html="<html><body><div id='app'>学生门户</div></body></html>",
    )

    result = await client.fetch_grades(cookies={}, semester="")

    assert result["success"] is False
    assert result["reason"] == "UNRECOGNIZED_PAGE"
    assert result["rows"] == []
    assert result["headers"] == []
    assert result["row_count"] == 0
    assert result["malformed_rows"] == 0


@pytest.mark.anyio
async def test_grades_zero_rows_is_success_with_empty_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = AcademicClient()
    _patch_fetch_html(monkeypatch, client, html=_table_html(HEADERS, []))

    result = await client.fetch_grades(cookies={}, semester="")

    # 表头完整 + 0 行是「暂无数据」的正常页；空 rows 不写缓存由仓库层守住。
    assert result["success"] is True
    assert "reason" not in result
    assert result["rows"] == []
    assert result["headers"] == HEADERS
    assert result["row_count"] == 0
    assert result["malformed_rows"] == 0


@pytest.mark.anyio
async def test_grades_missing_required_headers_are_unrecognized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = AcademicClient()
    headers = ["序号", "开课学期"]
    _patch_fetch_html(
        monkeypatch,
        client,
        html=_table_html(headers, [["1", "2024-2025-1"]]),
    )

    result = await client.fetch_grades(cookies={}, semester="")

    assert result["success"] is False
    assert result["reason"] == "UNRECOGNIZED_PAGE"
    assert result["rows"] == []
    assert result["headers"] == []


@pytest.mark.anyio
async def test_grades_empty_headers_are_unrecognized(monkeypatch: pytest.MonkeyPatch) -> None:
    client = AcademicClient()
    _patch_fetch_html(
        monkeypatch,
        client,
        html=(
            "<html><body>"
            '<table id="dataList"><tr><th>   </th></tr></table>'
            "</body></html>"
        ),
    )

    result = await client.fetch_grades(cookies={}, semester="")

    assert result["success"] is False
    assert result["reason"] == "UNRECOGNIZED_PAGE"
    assert result["rows"] == []
    assert result["headers"] == []
