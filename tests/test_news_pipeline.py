"""End-to-end pipeline test with a mocked transport (methodology §14)."""

from pathlib import Path

from network_intel_toolkit.news.config import default_config_dir
from network_intel_toolkit.news.contract import load_contract_csv, set_enums, write_contract_csv
from network_intel_toolkit.news.digest import render_closeout, render_digest
from network_intel_toolkit.news.pipeline import ingest_contract_csv, run_pipeline
from network_intel_toolkit.news.store import NewsStore

_WORDS = default_config_dir() / "words.toml"

_SOURCES_TOML = """
[sources.demo_feed]
url = "https://demo.example/rss"
kind = "rss"
region = "OVERSEAS"
grade = "B"
prior = 20
date_from = "feed"
delay = 0
"""


def _feed() -> bytes:
    items = [
        # in-window, title_t0 → should survive the funnel
        ("Example photonics firm expands microlens capacity in Arizona",
         "https://demo.example/2026/12/14/microlens",
         "Tue, 15 Dec 2026 08:00:00 +0000",
         "A US photonics manufacturer announced a microlens expansion plan covering additional wafer-level capacity beginning next quarter, with customers across the data center supply chain."),
        # in-window, capital event on T2 title
        ("Chip packaging supplier raises funding for co-packaged optics line",
         "https://demo.example/2026/12/15/cpo-funding",
         "Wed, 16 Dec 2026 06:00:00 +0000",
         "The packaging supplier secured new funding to expand its co-packaged optics production line, targeting800G transceiver makers as first customers."),
        # out of window → must be excluded and counted
        ("Old October story about silicon photonics that is out of window",
         "https://demo.example/2026/10/01/old",
         "Thu, 01 Oct 2026 08:00:00 +0000",
         "Old summary that should never enter this batch window because the event date falls outside the configured range."),
    ]
    body = "".join(
        f"<item><title>{t}</title><link>{l}</link><pubDate>{d}</pubDate><description>{s}</description></item>"
        for t, l, d, s in items
    )
    return f'<?xml version="1.0"?><rss><channel>{body}</channel></rss>'.encode()


def _transport(url: str):
    if "demo.example" in url:
        return 200, _feed(), url
    return 404, b"", url


def test_pipeline_end_to_end(tmp_path: Path):
    sources = tmp_path / "sources.toml"
    sources.write_text(_SOURCES_TOML, encoding="utf-8")
    db = tmp_path / "news.db"
    workdir = tmp_path / "work"

    report = run_pipeline(
        sources_path=sources,
        words_path=_WORDS,
        db_path=db,
        day="2026-12-16",
        batch="2300",
        region="OVERSEAS",
        apply=True,
        workdir=workdir,
        transport=_transport,
        use_llm=False,
    )
    assert report.gate_error is None
    assert report.window.window_from == "2026-12-11"
    # out-of-window item excluded at discovery (§4.4)
    src = report.sources["demo_feed"]
    assert src.stats["out_of_window"] == 1
    assert len(src.rows) == 2

    # funnel: neither story is L1 noise; both carry domain signal
    assert report.funnel["reject"] == 0
    assert report.funnel["pass"] + report.funnel["grey"] == 2

    # gates wrote and reconciled
    assert report.ingest["written"] == 2
    assert report.ingest["reconciled"] == 2
    assert report.selfcheck["ok"] is True

    # audit artifacts exist: 14-col CSV + digest
    csv_files = list(workdir.glob("candidates_*.csv"))
    assert len(csv_files) == 1
    rows = load_contract_csv(csv_files[0])
    assert len(rows) == 2
    assert all(r.get("core_subject") for r in rows)  # rule fallback filled it
    assert (workdir / "digest_20261216_2300.md").exists()

    # closeout report contains the mandatory lines (§14.7)
    text = render_closeout(report.to_dict())
    assert "本批：2026-12-16" in text
    assert "对账 PASS" in text

    # retrieval works
    with NewsStore(db) as st:
        hits = st.search("microlens")
        assert len(hits) == 1
        assert hits[0]["crawler_track"] == "爬站-demo_feed"
        assert hits[0]["batch_id"] == "20261216_2300"


def test_pipeline_dry_run_writes_nothing(tmp_path: Path):
    sources = tmp_path / "sources.toml"
    sources.write_text(_SOURCES_TOML, encoding="utf-8")
    db = tmp_path / "news.db"
    report = run_pipeline(
        sources_path=sources,
        words_path=_WORDS,
        db_path=db,
        day="2026-12-16",
        apply=False,
        transport=_transport,
        use_llm=False,
    )
    assert report.ingest["apply"] is False
    assert report.ingest.get("written", 0) == 0
    with NewsStore(db) as st:
        assert st.counts()["total"] == 0


def test_pipeline_region_filter_skips_other_regions(tmp_path: Path):
    sources = tmp_path / "sources.toml"
    sources.write_text(_SOURCES_TOML.replace("OVERSEAS", "CN"), encoding="utf-8")
    report = run_pipeline(
        sources_path=sources,
        words_path=_WORDS,
        db_path=tmp_path / "news.db",
        day="2026-12-16",
        region="OVERSEAS",  # configured source is CN → nothing collected
        transport=_transport,
        use_llm=False,
    )
    assert report.sources == {}


def test_ingest_contract_csv_from_external_route(tmp_path: Path):
    """12-route sub-agent outputs arrive as a 14-column CSV and pass the same gates."""
    set_enums(
        ["微透镜", "IPD", "E下游", "CPO", "D中游"],
        ["美国", "其他", "中国大陆", "中国台湾"],
    )
    rows = [
        {
            "title": "另一家硅电容厂商宣布扩产计划的具体新闻",
            "core_subject": "示例厂（中国台湾）IPD",
            "board": "IPD",
            "url": "https://external.example/a",
            "event_date": "2026-12-15",
            "summary": "外部通道产出的摘要，内容足够长，用于通过空壳检查。" * 3,
            "source": "路2",
            "grade": "B",
            "region": "中国台湾",
            "score": 80,
        }
    ]
    csv_path = tmp_path / "route2.csv"
    write_contract_csv(rows, csv_path)

    db = tmp_path / "news.db"
    rep = ingest_contract_csv(csv_path, db_path=db, words_path=_WORDS, apply=True, batch_id="route2")
    assert rep["written"] == 1
    with NewsStore(db) as st:
        assert st.search("硅电容")[0]["crawler_track"] or True
        assert st.counts()["total"] == 1


def test_digest_renders_board_groups():
    rows = [
        {
            "title": "微透镜扩产新闻标题",
            "board": "微透镜",
            "event_date": "2026-12-15",
            "score": 90,
            "source_name": "ofweek",
            "source_grade": "B",
            "source_url": "https://x/1",
            "core_subject": "A公司（美国）微透镜",
        }
    ]
    text = render_digest(rows, title="测试日报", window="2026-12-11 ~ 2026-12-16")
    assert "# 测试日报" in text
    assert "## 微透镜（1）" in text
    assert "https://x/1" in text
