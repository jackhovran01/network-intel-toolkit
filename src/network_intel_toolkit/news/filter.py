"""Judgment layer: L1 hard reject → L2 scoring → evidence tiers → board (methodology §8).

Key behaviors mirrored from the methodology:

* L1 rules match only when *all* groups hit; domain exemptions are checked
  first (豁免优先于黑名单) — order is part of the logic, not style.
* L2 uses distinct-term counts per tier, only the highest title tier counts,
  body hits accumulate with a cap, plus amount/spec/body-length bonuses,
  competitor weight, policy/capital bonus and the site prior.
* Evidence tier drives the thresholds; ``body_weak`` has TH_PASS=999 (never
  auto-pass) but — per §8.7 fix — is *forced into grey* instead of being
  silently rejected when ``force_grey_body_weak`` is on.
* Board comes from title tiers first; the body fallback needs the term to
  repeat ≥ ``body_board_min_repeats`` times.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .config import WordsConfig

__all__ = ["filter_rows", "hard_reject", "score_row", "FilterResult"]

_TIER_WEIGHT_KEY = {"title_t0": "title_t0", "title_t1": "title_t1", "title_t2": "title_t2"}

_AMOUNT_RE = re.compile(
    r"(?:[¥$€£]\s?\d|\d[\d,.]*\s?(?:亿|万美元|亿元|万元|million|billion|USD|CNY|EUR|JPY|KRW|EUR))",
    re.I,
)
_SPEC_RE = re.compile(r"\b(?:1\.6\s?T|800\s?G|400\s?G|200\s?G|100\s?G|\d+(?:\.\d+)?\s?nm)\b", re.I)


def _term_pattern(term: str) -> re.Pattern[str]:
    t = term.strip()
    # Short latin tokens get lookarounds (never \b: it fails against CJK, §12 pit #10).
    if t and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./_-]*", t) and len(t) <= 8:
        return re.compile(r"(?<![A-Za-z0-9])" + re.escape(t) + r"(?![A-Za-z0-9])", re.I)
    return re.compile(re.escape(t), re.I)


class _Matcher:
    """Compile-once term matcher keyed by the exact term string."""

    def __init__(self) -> None:
        self._cache: dict[str, re.Pattern[str]] = {}

    def hits(self, text: str, terms: list[str]) -> list[str]:
        if not text:
            return []
        out: list[str] = []
        for term in terms:
            pat = self._cache.get(term)
            if pat is None:
                pat = self._cache[term] = _term_pattern(term)
            if pat.search(text):
                out.append(term)
        return out

    def count(self, text: str, term: str) -> int:
        if not text:
            return 0
        pat = self._cache.get(term)
        if pat is None:
            pat = self._cache[term] = _term_pattern(term)
        return len(pat.findall(text))


_M = _Matcher()


# --------------------------------------------------------------------------- L1


def hard_reject(title: str, body: str, words: WordsConfig) -> str | None:
    """L1: return ``L1:<rule_id>`` when the row is clearly irrelevant, else None."""
    hay_t, hay_b = title or "", body or ""
    for rule in words.blacklist:
        if _M.hits(hay_t, rule.exempt) or _M.hits(hay_b, rule.exempt):
            continue  # 豁免优先于黑名单
        if all(_M.hits(hay_t, g) or _M.hits(hay_b, g) for g in rule.groups):
            return f"L1:{rule.id}"
    return None


# --------------------------------------------------------------------------- L2


@dataclass
class FilterResult:
    decision: str  # "reject" | "grey" | "pass"
    note: str
    score: int
    tier: str
    board: str | None
    t0_hits: list[str]


def _board_for(terms: list[str], words: WordsConfig) -> str | None:
    counts: dict[str, int] = {}
    for t in terms:
        b = words.boards.get(t)
        if b:
            counts[b] = counts.get(b, 0) + 1
    if not counts:
        return None
    # ties resolved by configured board order (stable, auditable)
    best = max(counts.values())
    for b in words.board_keys:
        if counts.get(b) == best:
            return b
    return max(counts.items(), key=lambda kv: kv[1])[0]


def score_row(title: str, body: str, site: str, words: WordsConfig, prior: int | None = None) -> FilterResult:
    w = words.weights
    title, body = title or "", body or ""

    t0_t, t1_t, t2_t = _M.hits(title, words.t0), _M.hits(title, words.t1), _M.hits(title, words.t2)
    t0_b, t1_b, t2_b = _M.hits(body, words.t0), _M.hits(body, words.t1), _M.hits(body, words.t2)

    score = 0.0
    # highest title tier only, distinct categories capped at 2 (§8.3.2)
    if t0_t:
        score += w["title_t0"] * min(len(t0_t), 2)
    elif t1_t:
        score += w["title_t1"] * min(len(t1_t), 2)
    elif t2_t:
        score += w["title_t2"] * min(len(t2_t), 2)

    body_part = 0.0
    body_part += w["body_t0"] * len(set(t0_b))
    body_part += w["body_t1"] * len(set(t1_b))
    body_part += w["body_t2"] * len(set(t2_b))
    score += min(body_part, w["cap_body"])

    if _M.hits(body, words.competitors) or _M.hits(title, words.competitors):
        if _M.hits(title, words.competitors):
            score += w["comp_title"]
        if _M.hits(body, words.competitors):
            score += w["comp_body"]
    if _M.hits(title, words.policy_terms):
        score += w["policy_title"]
    if _M.hits(body, words.policy_terms):
        score += w["policy_body"]
    if _M.hits(title, words.capital_terms):
        score += w["capital_title"]
    if _M.hits(body, words.capital_terms):
        score += w["capital_body"]
    if _AMOUNT_RE.search(body):
        score += w["amount"]
    if _SPEC_RE.search(body):
        score += w["spec"]
    if len(body) >= 1200:
        score += w["body_long"]
    elif len(body) >= 600:
        score += w["body_mid"]

    # site prior: row-level value (sources.toml) wins; words.toml site_priors is the
    # fallback for externally produced CSV rows (§8.3.3, §13.6(1))
    if prior is None:
        prior = words.site_priors.get(site, 0)
    score += int(prior)
    score_i = int(round(score))

    # evidence tier (§8.3.4)
    if t0_t:
        tier = "title_t0"
    elif t1_t:
        tier = "title_t1"
    elif t2_t:
        tier = "title_t2"
    elif t0_b:
        tier = "body_t0"
    else:
        tier = "body_weak"

    # board (§8.4)
    board: str | None = None
    if t0_t:
        board = _board_for(t0_t, words)
    elif t1_t:
        board = _board_for(t1_t, words)
    elif t2_t:
        board = _board_for(t2_t, words)
    if board is None:
        repeated = [t for t in words.t0 if _M.count(body, t) >= words.body_board_min_repeats]
        if repeated:
            board = _board_for(repeated, words)

    th_pass = words.th_pass.get(tier, 999)
    th_grey = words.th_grey.get(tier, 0)

    if tier == "body_weak" and words.force_grey_body_weak:
        # §8.7 fix: never auto-pass (999 stands), but never silently drop either.
        return FilterResult(
            decision="grey",
            note=f"L2:{tier} score={score_i} force_grey",
            score=score_i,
            tier=tier,
            board=board,
            t0_hits=t0_t or t0_b,
        )
    if score_i >= th_pass and board:
        return FilterResult("pass", f"L2:{tier} score={score_i} pass", score_i, tier, board, t0_t or t0_b)
    if board is None and score_i >= th_pass:
        # 分数够但无板块 → grey (board is a hard prerequisite for pass)
        return FilterResult("grey", f"L2:{tier} score={score_i} no_board", score_i, tier, None, t0_t or t0_b)
    if score_i >= th_grey:
        return FilterResult("grey", f"L2:{tier} score={score_i} grey", score_i, tier, board, t0_t or t0_b)
    return FilterResult("reject", f"L2:{tier} score={score_i}<grey:{int(th_grey)}", score_i, tier, board, t0_t or t0_b)


def filter_rows(rows: list[dict[str, Any]], words: WordsConfig) -> dict[str, int]:
    """Annotate each row in place with decision/score/board/filter_note."""
    counts = {"pass": 0, "grey": 0, "reject": 0}
    for row in rows:
        title = row.get("title", "")
        body = row.get("body", "") or row.get("summary", "")
        l1 = hard_reject(title, body, words)
        if l1:
            row["decision"] = "reject"
            row["filter_note"] = l1
            row["score"] = 0
            row["board"] = ""
            counts["reject"] += 1
            continue
        res = score_row(title, body, row.get("source", ""), words, prior=row.get("prior"))
        row["decision"] = res.decision
        row["filter_note"] = res.note
        row["score"] = res.score
        row["board"] = res.board or ""
        row["_t0_hits"] = res.t0_hits
        counts[res.decision] += 1
    return counts
