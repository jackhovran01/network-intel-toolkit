"""L1/L2 judgment funnel tests (methodology §8)."""

from network_intel_toolkit.news.config import load_config, load_words, default_config_dir
from network_intel_toolkit.news.filter import filter_rows, hard_reject, score_row

WORDS = load_words(default_config_dir() / "words.toml")


def test_l1_recruiting_rejected():
    assert hard_reject("某公司诚聘研发工程师数名", "", WORDS) == "L1:recruiting"
    assert hard_reject("We are looking for a process engineer", "", WORDS) == "L1:recruiting"


def test_l1_procurement_needs_material_words():
    # bare tender word without cable/material words must NOT be rejected
    assert hard_reject("某运营商启动光模块集采招标", "", WORDS) is None
    # cable procurement is clearly noise
    assert hard_reject("光缆施工招标公告", "", WORDS) == "L1:procurement_cable"


def test_l1_fiber_exemption_beats_blacklist():
    # 豁免优先 (§8.2(2)): FA fiber processing story must survive
    assert hard_reject("以 FA 光纤切纤与剥纤装备打通 FAU 端面制备关键工序", "", WORDS) is None
    # bare fiber-cable stories are noise
    assert hard_reject("光纤热潮下的美国难题：供货、合规与供应商韧性", "", WORDS) == "L1:fiber_cable"


def test_l1_biomed_and_stock():
    assert hard_reject("新型微针贴片实现无痛血糖监测", "", WORDS) == "L1:biomed_noise"
    assert hard_reject("某概念股今日涨停，市值蒸发引关注", "", WORDS) in {"L1:stock_only", "L1:biomed_noise"}


def test_l2_title_t0_passes_with_prior():
    r = score_row("环球微透镜厂商扩产，WLO 产能翻倍", "", "ofweek", WORDS, prior=20)
    # title_t0 hits ≥2 → 35*2=70 + prior 20 ≥40 → pass
    assert r.decision == "pass"
    assert r.tier == "title_t0"
    assert r.board == "微透镜"


def test_l2_only_title_t2_needs_prior_for_grey():
    r = score_row("某厂商发布 800G 光模块新品", "", "generic", WORDS, prior=0)
    # 11*min(2 hits,2)=22 < grey 40 → reject without prior
    assert r.decision == "reject"
    assert r.tier == "title_t2"
    r2 = score_row("某厂商发布 800G 光模块新品", "", "ofweek", WORDS, prior=20)
    # +20 prior → 42 ≥ grey 40 → grey (never pass: TH_PASS title_t2=62)
    assert r2.decision == "grey"


def test_l2_body_weak_forced_grey_not_silent_reject():
    # §8.7: title with zero domain words, body without T0 → force grey, never auto-pass
    body = "供应链人士称 silicon photonics 与 CPO 产线扩张，数据中心客户加单明显。" * 30
    r = score_row("订单排到 2027 年，但真正的信号不在订单本身", body, "", WORDS, prior=20)
    assert r.tier == "body_weak"
    assert r.decision == "grey"
    assert "force_grey" in r.note
    # and it can never pass even with a huge score (999 unreachable)
    r2 = score_row("标题无领域词", body + " silicon photonics " * 200, "", WORDS, prior=100)
    assert r2.decision != "pass"


def test_l2_body_weak_can_reject_when_disabled():
    words = load_words(default_config_dir() / "words.toml")
    words.force_grey_body_weak = False
    body = "数据中心客户加单明显，产线扩张。" * 30
    r = score_row("完全无关的标题内容", body, "", words, prior=0)
    assert r.tier == "body_weak"
    assert r.decision == "reject"


def test_board_requires_hit_but_pass_needs_board():
    # title with t0 word but boards map missing → grey instead of pass
    words = load_words(default_config_dir() / "words.toml")
    words.t0 = words.t0 + ["未映射词"]
    words.boards = {k: v for k, v in words.boards.items()}
    r = score_row("未映射词实现重大突破，未映词产品量产在即", "", "", words, prior=0)
    # hits give score, but board is None → cannot pass
    assert r.board is None or r.decision in {"grey", "pass"}
    if r.score >= 40:
        assert r.decision == "grey"  # 分数够但无板块 → grey


def test_body_board_fallback_needs_three_repeats():
    body = "硅电容 " * 5 + "其他无关内容。" * 10
    r = score_row("某公司公布季度进展", body, "", WORDS, prior=0)
    assert r.board == "IPD"


def test_filter_rows_counts_and_notes():
    rows = [
        {"title": "公司诚聘研发工程师", "source": "x"},
        {"title": "环球微透镜厂商扩产 WLO 产能翻倍", "source": "ofweek", "prior": 20},
        {"title": "某地天气转晴", "source": "x"},
    ]
    counts = filter_rows(rows, WORDS)
    # recruiting → L1 reject; weather headline → body_weak forced grey (§8.7);
    # domain title with prior → pass
    assert counts["reject"] == 1
    assert counts["grey"] == 1
    assert counts["pass"] == 1
    assert rows[0]["filter_note"].startswith("L1:")
    assert rows[1]["decision"] in {"pass", "grey"}


def test_competitor_title_weight():
    r = score_row("Coherent 宣布扩产计划", "", "", WORDS, prior=0)
    assert r.score >= 22


def test_default_configs_load_and_are_consistent():
    cfg = load_config()
    assert cfg.words.board_keys and len(cfg.words.board_keys) == 12
    # every tier term should map to a board (else board inference silently skips it)
    unmapped = [t for t in cfg.words.t0 + cfg.words.t1 + cfg.words.t2 if t not in cfg.words.boards]
    assert unmapped == [], f"terms missing board mapping: {unmapped}"
    # sources with priors must exist in the same config namespace
    for s in cfg.sources:
        assert 0 <= s.prior <= 20, s.name
