"""Store gates, dedup, reconciliation, search, selfcheck (methodology §9/§10)."""

import pytest

from network_intel_toolkit.news.contract import set_enums
from network_intel_toolkit.news.store import GateError, NewsStore, dedup_hash

# contract enums are process-global; re-pin them before every test in this module
# so earlier modules' narrow enum sets cannot leak in (that leak IS a real hazard
# of global validation state — see also contract.set_enums docs)
@pytest.fixture(autouse=True)
def _pin_enums():
    set_enums(["微透镜", "IPD", "E下游"], ["美国", "其他", "中国大陆"])
    yield
    set_enums([], [])


def _row(**over):
    row = {
        "title": "环球微透镜厂商扩产 WLO 产能翻倍",
        "core_subject": "示例公司（美国）微透镜",
        "board": "微透镜",
        "url": "https://example.com/news/1",
        "event_date": "2026-12-15",
        "summary": "这是一段足够长的摘要。" * 10,
        "full_text": "",
        "source": "ofweek",
        "grade": "B",
        "region": "美国",
        "keywords": "微透镜",
        "score": 90,
        "is_paper": "0",
        "crawler_track": "爬站-ofweek",
        "filter_note": "L2:title_t0 score=90 pass",
    }
    row.update(over)
    return row


def test_dedup_hash_keys():
    a = dedup_hash("标题甲", "2026-12-15", "主体A")
    b = dedup_hash("标题甲", "2026-12-15", "主体B")
    c = dedup_hash("标题甲", "2026-12-16", "主体A")
    # default title_date: subject wording instability must NOT defeat dedup (§9.3)
    assert a == b
    assert a != c
    # legacy key available for compatibility
    assert dedup_hash("标题甲", "2026-12-15", "主体A", "subject_title") != dedup_hash(
        "标题甲", "2026-12-15", "主体B", "subject_title"
    )


def test_g1_drops_fatal_rows():
    with NewsStore(":memory:") as st:
        rep = st.ingest([_row(), _row(title="短"), _row(event_date="bad")], apply=False)
        assert rep["g1_dropped"] == 2
        assert rep["compliant"] == 1
        assert "标题缺失或过短" in rep["g1_reasons"]


def test_g2_stops_on_too_many_shells():
    shells = [_row(summary="短", full_text="", title=f"空壳新闻标题{i}") for i in range(6)]
    with NewsStore(":memory:") as st:
        with pytest.raises(GateError) as ei:
            st.ingest(shells, apply=True, max_shells=5)
        assert ei.value.gate == "G2"


def test_shells_are_rejected_even_below_threshold():
    with NewsStore(":memory:") as st:
        rep = st.ingest(
            [_row(summary="短", full_text=""), _row(title="另一条正常新闻标题", url="https://example.com/news/2")],
            apply=True,
            max_shells=5,
        )
        assert rep["shells"] == 1
        assert rep["written"] == 1
        assert st.counts()["total"] == 1  # shell never occupies a dedup key (不变量三)


def test_g3_stops_when_nothing_compliant():
    with NewsStore(":memory:") as st:
        with pytest.raises(GateError) as ei:
            st.ingest([_row(title="短")], apply=True)
        assert ei.value.gate == "G3"


def test_g4_g5_write_and_reconcile():
    with NewsStore(":memory:") as st:
        rep = st.ingest([_row(), _row(title="另一条硅电容扩产新闻", board="IPD")], apply=True, batch_id="20261215_2300")
        assert rep["written"] == 2
        assert rep["reconciled"] == 2
        assert st.counts()["total"] == 2


def test_dedup_across_batches():
    with NewsStore(":memory:") as st:
        st.ingest([_row()], apply=True, batch_id="b1")
        rep2 = st.ingest([_row()], apply=True, batch_id="b2")
        assert rep2["skipped_existing"] == 1
        assert rep2["written"] == 0
        assert st.counts()["total"] == 1  # unique index is the final arbiter (§9.2.2)


def test_inbatch_duplicates_collapse():
    with NewsStore(":memory:") as st:
        rep = st.ingest([_row(), _row()], apply=True)
        assert rep["dups"] == 1
        assert rep["written"] == 1


def test_search_filters_and_orders():
    with NewsStore(":memory:") as st:
        st.ingest(
            [
                _row(),
                _row(title="另一条硅电容扩产新闻标题", board="IPD", event_date="2026-12-14", score=50),
                _row(title="800G 光模块需求旺盛的一则新闻", board="E下游", event_date="2026-12-13", score=70),
            ],
            apply=True,
        )
        hits = st.search("硅电容")
        assert len(hits) == 1
        assert st.search(board="IPD")[0]["board"] == "IPD"
        recent = st.recent(since="2026-12-14")
        assert len(recent) == 2
        assert recent[0]["score"] >= recent[1]["score"] or recent[0]["event_date"] >= recent[1]["event_date"]


def test_cleanup_duplicates_safe_delete():
    with NewsStore(":memory:") as st:
        # same url+date+title, identical body → safe to remove extras (§9.3)
        st.ingest([_row(), _row()], apply=True)  # second collapses via unique index…
        # …bypass the index to simulate historical bad data
        import hashlib

        h = hashlib.sha256(b"x").hexdigest()
        for i in range(2):
            st.conn.execute(
                "INSERT INTO news_events (dedup_hash,title,core_subject,board,source_url,event_date,retrieved_date,summary,full_text,source_name,source_grade,collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{h}{i}", "同一条历史新闻", "主体", "微透镜", "https://u", "2026-12-01", "2026-12-01", "s", "同一段正文", "x", "B", "t"),
            )
        st.conn.commit()
        rep = st.cleanup_duplicates(apply=False)
        assert rep["groups"] == 1
        assert rep["would_remove"] == 1
        rep = st.cleanup_duplicates(apply=True)
        assert rep["removed"] == 1


def test_selfcheck_flags_problems():
    with NewsStore(":memory:") as st:
        st.ingest(
            [
                _row(),
                _row(title="第二条完全不同的新闻标题", event_date="2026-12-15"),
            ],
            apply=True,
        )
        # mark one row out_of_window to prove the check fires
        st.conn.execute("UPDATE news_events SET out_of_window='2026-10-01' WHERE id=1")
        st.conn.commit()
        out = st.selfcheck(window_from="2026-12-11", window_to="2026-12-16", expected_min=1, expected_max=10)
        by_name = {c["name"]: c for c in out["checks"]}
        assert by_name["out_of_window 全空"]["ok"] is False
        assert out["ok"] is False

        st.conn.execute("UPDATE news_events SET out_of_window='' WHERE id=1")
        st.conn.commit()
        out2 = st.selfcheck(window_from="2026-12-11", window_to="2026-12-16", expected_min=1, expected_max=10)
        assert out2["ok"] is True


def test_selfcheck_baseline_and_zero_sources():
    with NewsStore(":memory:") as st:
        st.ingest([_row()], apply=True)
        out = st.selfcheck(expected_min=200, expected_max=240, expected_sources=["ofweek", "iccsz"])
        by_name = {c["name"]: c for c in out["checks"]}
        assert by_name["总量在基线区间"]["ok"] is False
        assert by_name["在采站都有产出"]["ok"] is False
        assert out["zero_sources"] == ["iccsz"]  # ofweek produced rows, iccsz is silent
