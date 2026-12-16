"""Field completion: rule-based fallback + optional LLM enrichment (methodology §8.5/§10.4).

Rule fallback always works offline and is what keeps the pipeline unattended-safe;
when ``LLM_BASE``/``LLM_KEY``/``LLM_MODEL`` are set, grey/pass rows are judged
by an OpenAI-compatible endpoint (JSON-only, missing-field retry) and failures
degrade back to rules with a ``rule`` marker in ``filter_note`` (§8.5.4).
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any

from .config import WordsConfig

__all__ = ["enrich_rows", "han_count", "detect_language", "LLMClient"]

_HAN_RE = re.compile(r"[一-鿿]")
_EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]*")

# 主体抽取：机构/公司/大学模式（规则兜底，标注 rule）
_ORG_RES = [
    re.compile(r"([\w一-鿿（）()·]{2,30}?(?:股份有限公司|有限公司|集团|研究院|研究所|大学|学院|实验室|中心))"),
    re.compile(r"([\w][\w .&'-]{1,40}?(?:Corp\.|Corporation|Inc\.|Ltd\.|LLC|GmbH|Co\.|plc|K\.K\.|S\.A\.))"),
]

# 地区归一（8 值之一，见 words.toml [regions]）
_REGION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("美国", re.compile(r"美国|United States|\bU\.S\.|\bUSA\b|\bUS\b|American|Arizona|California|Texas", re.I)),
    ("日本", re.compile(r"日本|Japan|Japanese|Tokyo|日经", re.I)),
    ("韩国", re.compile(r"韩国|Korea|Korean|Seoul|三星|SK海力士|LG电子", re.I)),
    ("欧洲", re.compile(r"欧洲|Europe|European|\bEU\b|Germany|德国|France|法国|Netherlands|荷兰|UK|英国|Switzerland|瑞士", re.I)),
    ("中国台湾", re.compile(r"中国台湾|台湾|Taiwan|台积电|TSMC|新竹", re.I)),
    ("中国香港", re.compile(r"中国香港|香港|Hong Kong|\bHK\b", re.I)),
    ("中国大陆", re.compile(r"中国大陆|中国|北京|上海|深圳|广东|江苏|浙江|华为|中兴|中科院", re.I)),
]


def han_count(text: str) -> int:
    """Count CJK characters — the summary guard's unit of measure (§10.4)."""
    return len(_HAN_RE.findall(text or ""))


def word_count(text: str) -> int:
    return len(_EN_WORD_RE.findall(text or ""))


def detect_language(title: str, summary: str, body: str) -> str:
    """Language probe per §10.4: never trust a stored language field."""
    probe = f"{title} {summary} {(body or '')[:3000]}"
    han = han_count(probe)
    en = word_count(probe)
    if han + en == 0:
        return "zh"
    return "en" if han / (han + en) < 0.15 else "zh"


def _truncate_sentence(text: str, limit: int) -> str:
    """Cut at a sentence boundary at/after ~80% of the limit; hard cut as last resort (§10.5)."""
    if len(text) <= limit:
        return text
    floor = int(limit * 0.8)
    for i in range(limit, floor - 1, -1):
        if i < len(text) and text[i - 1] in "。！？.!?;；":
            return text[:i]
    return text[:limit]


def rule_core_subject(title: str, source: str) -> str:
    for rx in _ORG_RES:
        m = rx.search(title)
        if m:
            return m.group(1).strip(" 的，,")
    # fall back to the source name — honest rather than invented (§8.5.2)
    return source or ""


def rule_region(text: str) -> str:
    for name, rx in _REGION_PATTERNS:
        if rx.search(text or ""):
            return name
    return "其他"


def rule_summary(summary: str, body: str, lang: str) -> str:
    """Summary guard: 150-200 汉字 target, sentence cut at 200; English by words (§10.4)."""
    text = re.sub(r"\s+", " ", (summary or "")).strip()
    if not text:
        body = re.sub(r"\s+", " ", (body or "")).strip()
        text = _truncate_sentence(body, 600) if body else ""
    if lang == "en":
        words = text.split()
        if len(words) > 220:
            text = " ".join(words[:220])
        return text
    han = han_count(text)
    if han > 200:
        # truncate at the 200th CJK char, then walk back to a sentence boundary
        seen = 0
        cut = len(text)
        for i, ch in enumerate(text):
            if _HAN_RE.match(ch):
                seen += 1
                if seen >= 200:
                    cut = i + 1
                    break
        text = _truncate_sentence(text[: max(cut, 160)], cut)
    return text


def _detect_doi(row: dict[str, Any]) -> str:
    doi = str(row.get("doi", "") or "").strip()
    if doi:
        return doi
    url = str(row.get("url", "") or "")
    m = re.search(r"(10\.\d{4,9}/[^\s?#]+)", url)
    if m:
        return m.group(1).rstrip(".,")


def enrich_rows(rows: list[dict[str, Any]], words: WordsConfig, llm: "LLMClient | None" = None) -> dict[str, int]:
    """Fill core_subject / region / summary / keywords / language / is_paper / doi.

    LLM first (when configured) for rows that need judgment; rules for the rest.
    """
    stats = {"llm": 0, "rule": 0, "retried": 0, "failed": 0}
    for row in rows:
        if row.get("decision") == "reject":
            continue
        title = row.get("title", "")
        body = row.get("body", "") or ""
        summary = row.get("summary", "") or ""
        lang = detect_language(title, summary, body)

        need_llm = llm is not None and (not row.get("core_subject") or row.get("decision") == "grey")
        applied = False
        if need_llm:
            out = llm.judge(row, words)
            if out:
                row.update({k: v for k, v in out.items() if v})
                stats["llm"] += 1
                applied = True
            else:
                stats["failed"] += 1

        if not row.get("core_subject"):
            row["core_subject"] = rule_core_subject(title, row.get("source", ""))
        if not row.get("region"):
            row["region"] = rule_region(f"{title} {summary} {body[:800]}")
        if not row.get("summary"):
            row["summary"] = rule_summary(summary, body, lang)
        if not row.get("keywords"):
            hits = sorted(set(row.get("_t0_hits") or []))[:6]
            row["keywords"] = ",".join(hits)
        row.setdefault("language", lang)
        row["is_paper"] = "1" if ("arxiv.org" in row.get("url", "") or row.get("is_paper")) else "0"
        doi = _detect_doi(row)
        if doi:
            row["doi"] = doi
            row["is_paper"] = "1"
        if not applied:
            stats["rule"] += 1
        # mark rule fallback for audit (§8.5.4) — never pretend it was LLM-judged
        if "rule" not in (row.get("filter_note") or "") and not applied:
            row["filter_note"] = f"{row.get('filter_note', '')};rule".strip(";")
    return stats


class LLMClient:
    """Minimal OpenAI-compatible chat client driven by env vars (§8.5.4)."""

    def __init__(self, base: str, key: str, model: str, timeout: float = 60.0) -> None:
        self.base = base.rstrip("/")
        self.key = key
        self.model = model
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> "LLMClient | None":
        base = os.environ.get("LLM_BASE", "").strip()
        key = os.environ.get("LLM_KEY", "").strip()
        model = os.environ.get("LLM_MODEL", "").strip()
        if base and key and model:
            return cls(base, key, model)
        return None

    def _chat(self, prompt: str) -> str | None:
        payload = json.dumps(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                "response_format": {"type": "json_object"},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base}/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - endpoint from env
                data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]
        except Exception:
            return None

    def judge(self, row: dict[str, Any], words: WordsConfig) -> dict[str, Any] | None:
        """One JSON judgment: relevant/board/core_subject/summary/region (§8.5.2 skeleton)."""
        brief = words.llm_domain_brief or words.domain
        noise = "；".join(words.llm_noise) or "招聘、会议报名、纯股价涨跌"
        prompt = (
            f"你是产业情报分析员。业务：{brief}。\n"
            f"板块只能是这 {len(words.board_keys)} 个值之一：{', '.join(words.board_keys)}。\n"
            f"地区只能是：{', '.join(words.regions)}。\n"
            f"噪声类别：{noise}。\n"
            "给一条新闻的标题/来源/正文前1200字，输出 JSON 对象（不要 markdown）：\n"
            '{"relevant": true/false, "board": "...", "core_subject": "机构名（地区）产品/技术", '
            '"summary": "150-200汉字，只写源页事实，信息不足就写短", "region": "..."}\n'
            "core_subject 必填，不得用品类词当主体。\n\n"
            f"标题：{row.get('title','')}\n来源：{row.get('source','')}\n"
            f"规则初判：{row.get('filter_note','')}\n正文前1200字：{(row.get('body','') or '')[:1200]}"
        )
        for attempt in range(2):  # missing-field retry (§8.5.3)
            raw = self._chat(prompt)
            if not raw:
                continue
            try:
                start, end = raw.find("{"), raw.rfind("}")
                obj = json.loads(raw[start : end + 1])
            except (ValueError, json.JSONDecodeError):
                continue
            if not isinstance(obj, dict) or "core_subject" not in obj:
                continue  # 字段完整性问题 → 重试一次，绝不交残 JSON
            if obj.get("relevant") is False:
                row["decision"] = "reject"
                row["filter_note"] = f"{row.get('filter_note','')};llm_irrelevant".strip(";")
                return {"core_subject": "", "summary": "", "region": "", "board": ""}
            out: dict[str, Any] = {}
            if obj.get("board") in words.board_keys:
                out["board"] = obj["board"]
            cs = str(obj.get("core_subject", "")).strip()
            if cs and cs not in words.t0 and cs not in words.t1 and cs not in words.t2:
                out["core_subject"] = cs
            if str(obj.get("region", "")).strip() in words.regions:
                out["region"] = obj["region"].strip()
            sm = str(obj.get("summary", "")).strip()
            if sm:
                out["summary"] = sm[:1000]
            if attempt == 1:
                pass
            return out
        return None
