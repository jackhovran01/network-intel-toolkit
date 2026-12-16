"""14-column contract tests (methodology §2.1/§10.3)."""

import csv

from network_intel_toolkit.news.contract import (
    CONTRACT_COLUMNS,
    from_contract_row,
    load_contract_csv,
    set_enums,
    to_contract_row,
    validate_contract_row,
    write_contract_csv,
)


def _good_row(**over):
    row = {
        "title": "环球微透镜厂商扩产 WLO 产能翻倍",
        "core_subject": "示例公司（美国）微透镜",
        "board": "微透镜",
        "url": "https://example.com/news/1",
        "event_date": "2026-12-15",
        "summary": "示例摘要" * 30,
        "full_text": "",
        "source": "ofweek",
        "grade": "B",
        "region": "美国",
        "keywords": "微透镜",
        "score": 90,
        "is_paper": "0",
        "doi": "",
    }
    row.update(over)
    return row


def test_contract_columns_are_the_documented_fourteen():
    assert len(CONTRACT_COLUMNS) == 14
    assert CONTRACT_COLUMNS[:6] == ["标题", "核心主体", "板块", "链接", "日期", "摘要"]


def test_valid_row_passes():
    set_enums(["微透镜", "IPD"], ["美国", "其他"])
    fatal, shell = validate_contract_row(_good_row())
    assert fatal == []
    assert shell is False


def test_missing_required_fields_are_fatal():
    set_enums(["微透镜"], ["美国"])
    fatal, _ = validate_contract_row(_good_row(core_subject=""))
    assert any("核心主体" in f for f in fatal)
    fatal, _ = validate_contract_row(_good_row(board=""))
    assert any("板块" in f for f in fatal)
    fatal, _ = validate_contract_row(_good_row(event_date="2026/12/15"))
    assert any("日期" in f for f in fatal)
    fatal, _ = validate_contract_row(_good_row(url="ftp://x"))
    assert any("链接" in f for f in fatal)


def test_invented_enum_values_are_fatal():
    set_enums(["微透镜"], ["美国", "其他"])
    fatal, _ = validate_contract_row(_good_row(region="中国-广东"))
    assert any("地区" in f for f in fatal)
    fatal, _ = validate_contract_row(_good_row(board="光通信"))
    assert any("板块" in f for f in fatal)


def test_shell_detection():
    _, shell = validate_contract_row(_good_row(summary="太短", full_text=""))
    assert shell is True
    _, shell = validate_contract_row(_good_row(summary="太短", full_text="x" * 300))
    assert shell is False
    _, shell = validate_contract_row(_good_row(summary="摘要" * 50, full_text=""))
    assert shell is False


def test_roundtrip_to_contract_row():
    crow = to_contract_row(_good_row(is_paper="1", doi="10.1234/abc"))
    assert list(crow.keys())[:14] == CONTRACT_COLUMNS
    assert crow["是否论文"] == "是"
    assert crow["DOI"] == "10.1234/abc"
    back = from_contract_row({k: v for k, v in crow.items()})
    assert back["title"] == _good_row()["title"]
    assert back["is_paper"] == "1"


def test_alias_table_normalizes_csv_headers():
    # 12-route sub-agents may emit slightly different headers (§10.3)
    row = from_contract_row(
        {
            "新闻标题": "某公司发布新品公告全文内容",
            "事件日期": "2026-12-14",
            "source_url": "https://example.com/a",
            "URL": "",  # duplicate alias, first wins
            "主体": "某公司（中国台湾）IPD",
            "报告摘要": "摘要内容",
        }
    )
    assert row["title"] == "某公司发布新品公告全文内容"
    assert row["event_date"] == "2026-12-14"
    assert row["url"] == "https://example.com/a"
    assert row["core_subject"] == "某公司（中国台湾）IPD"
    assert row["summary"] == "摘要内容"


def test_csv_roundtrip_utf8_sig(tmp_path):
    path = tmp_path / "c.csv"
    rows = [_good_row(), _good_row(title="另一条硅电容扩产新闻标题", board="IPD")]
    n = write_contract_csv(rows, path)
    assert n == 2
    # utf-8-sig so Excel opens it without mojibake (§2.1)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    with path.open(encoding="utf-8-sig", newline="") as fh:
        header = next(csv.reader(fh))
    assert header[:14] == CONTRACT_COLUMNS
    back = load_contract_csv(path)
    assert len(back) == 2
    assert back[0]["title"] == rows[0]["title"]
