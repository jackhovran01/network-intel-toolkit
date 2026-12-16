"""TOML configuration for news sources and word matrices (methodology §4/§5/§8/§13).

Two files:

* ``sources.toml`` — discovery channels: mainland (region="CN") and overseas
  (region="OVERSEAS") packs, each entry with kind/URL/prior/grade.
* ``words.toml`` — T0/T1/T2 term matrices, board map, L1 blacklist rules with
  exemptions, L2 weights/thresholds, site priors, competitor list, regions.

Python >= 3.11 is required for these configs (stdlib ``tomllib``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:  # pragma: no cover - exercised only on py<3.11
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

__all__ = ["ConfigError", "SourceConfig", "BlacklistRule", "WordsConfig", "NewsConfig", "load_config", "default_config_dir"]


class ConfigError(ValueError):
    """Raised when a sources/words TOML file is missing or invalid."""


def default_config_dir() -> Path:
    return Path(__file__).resolve().parent / "default"


# --------------------------------------------------------------------------- sources


SOURCE_KINDS = ("rss", "sitemap", "list", "auto", "query")


@dataclass
class SourceConfig:
    name: str
    url: str
    kind: str = "auto"
    region: str = "CN"  # "CN" | "OVERSEAS"
    grade: str = "B"  # "A" primary/official | "B" trade media
    enabled: bool = True
    prior: int = 0  # site prior score 0..20 (methodology §8.3.3)
    encoding: str | None = None  # forced decoding; never trust HTTP headers
    url_pattern: str | None = None  # regex for list link extraction
    date_from: str = "url"  # "url" | "meta" | "feed"
    fetch_body: bool = True
    respect_robots: bool = False
    delay: float = 1.0  # per-domain politeness delay, seconds
    max_items: int = 40
    queries: list[str] = field(default_factory=list)
    notes: str = ""

    @property
    def pattern(self) -> re.Pattern[str] | None:
        if not self.url_pattern:
            return None
        return re.compile(self.url_pattern, re.I)


def _load_toml(path: Path) -> dict[str, Any]:
    if tomllib is None:  # pragma: no cover
        raise ConfigError("Loading news configs requires Python >= 3.11 (tomllib).")
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc


def load_sources(path: Path | str) -> list[SourceConfig]:
    data = _load_toml(Path(path))
    raw = data.get("sources")
    if not isinstance(raw, dict) or not raw:
        raise ConfigError(f"{path}: missing [sources.<name>] tables")
    out: list[SourceConfig] = []
    for name, cfg in raw.items():
        if not isinstance(cfg, dict):
            raise ConfigError(f"{path}: sources.{name} must be a table")
        kind = str(cfg.get("kind", "auto")).lower()
        if kind not in SOURCE_KINDS:
            raise ConfigError(f"{path}: sources.{name}.kind={kind!r} not in {SOURCE_KINDS}")
        url = str(cfg.get("url", "")).strip()
        enabled = bool(cfg.get("enabled", True))
        if enabled and not url:
            raise ConfigError(f"{path}: sources.{name} is enabled but has no url (禁止构造 URL — fill it or set enabled=false)")
        region = str(cfg.get("region", "CN")).upper()
        if region not in {"CN", "OVERSEAS"}:
            raise ConfigError(f"{path}: sources.{name}.region must be CN or OVERSEAS")
        grade = str(cfg.get("grade", "B")).upper()
        if grade not in {"A", "B"}:
            raise ConfigError(f"{path}: sources.{name}.grade must be A or B")
        date_from = str(cfg.get("date_from", "url")).lower()
        if date_from not in {"url", "meta", "feed"}:
            raise ConfigError(f"{path}: sources.{name}.date_from must be url|meta|feed")
        out.append(
            SourceConfig(
                name=name,
                url=url,
                kind=kind,
                region=region,
                grade=grade,
                enabled=enabled,
                prior=int(cfg.get("prior", 0)),
                encoding=cfg.get("encoding"),
                url_pattern=cfg.get("url_pattern"),
                date_from=date_from,
                fetch_body=bool(cfg.get("fetch_body", True)),
                respect_robots=bool(cfg.get("respect_robots", False)),
                delay=float(cfg.get("delay", 1.0)),
                max_items=int(cfg.get("max_items", 40)),
                queries=[str(q) for q in cfg.get("queries", [])],
                notes=str(cfg.get("notes", "")),
            )
        )
    return out


# --------------------------------------------------------------------------- words


@dataclass
class BlacklistRule:
    """L1 hard-reject rule: every group must hit (any term), unless an exempt term hits."""

    id: str
    groups: list[list[str]]
    exempt: list[str] = field(default_factory=list)


@dataclass
class WordsConfig:
    domain: str = ""
    regions: list[str] = field(default_factory=list)
    board_keys: list[str] = field(default_factory=list)
    t0: list[str] = field(default_factory=list)
    t1: list[str] = field(default_factory=list)
    t2: list[str] = field(default_factory=list)
    boards: dict[str, str] = field(default_factory=dict)  # term -> board key
    blacklist: list[BlacklistRule] = field(default_factory=list)
    competitors: list[str] = field(default_factory=list)
    policy_terms: list[str] = field(default_factory=list)
    capital_terms: list[str] = field(default_factory=list)
    site_priors: dict[str, int] = field(default_factory=dict)
    weights: dict[str, float] = field(default_factory=dict)
    th_pass: dict[str, float] = field(default_factory=dict)
    th_grey: dict[str, float] = field(default_factory=dict)
    force_grey_body_weak: bool = True  # §8.7 fix #1: never silently drop body-weak rows
    body_board_min_repeats: int = 3
    llm_domain_brief: str = ""
    llm_noise: list[str] = field(default_factory=list)


_DEFAULT_WEIGHTS = {
    "title_t0": 35.0,
    "title_t1": 22.0,
    "title_t2": 11.0,
    "body_t0": 6.0,
    "body_t1": 4.0,
    "body_t2": 2.0,
    "cap_body": 20.0,
    "comp_title": 22.0,
    "comp_body": 6.0,
    "amount": 5.0,
    "spec": 3.0,
    "body_long": 4.0,
    "body_mid": 2.0,
    "policy_title": 8.0,
    "policy_body": 3.0,
    "capital_title": 8.0,
    "capital_body": 3.0,
}

_DEFAULT_TH_PASS = {"title_t0": 40, "title_t1": 50, "title_t2": 62, "body_t0": 70, "body_weak": 999}
_DEFAULT_TH_GREY = {"title_t0": 28, "title_t1": 34, "title_t2": 40, "body_t0": 34, "body_weak": 40}


def load_words(path: Path | str) -> WordsConfig:
    data = _load_toml(Path(path))
    tiers = data.get("tiers", {})
    if not isinstance(tiers, dict) or not tiers.get("t0"):
        raise ConfigError(f"{path}: [tiers] with at least t0 terms is required")
    blacklist: list[BlacklistRule] = []
    for i, raw in enumerate(data.get("blacklist", [])):
        groups = raw.get("groups")
        if not groups or not all(isinstance(g, list) and g for g in groups):
            raise ConfigError(f"{path}: blacklist[{i}] needs non-empty groups = [[..],[..]]")
        extra = set(raw) - {"id", "groups", "exempt"}
        if extra:
            # catches the classic TOML trap: top-level keys declared after a [[table]] header
            raise ConfigError(
                f"{path}: blacklist[{i}] has misplaced keys {sorted(extra)} — move top-level keys above the first [table]"
            )
        blacklist.append(
            BlacklistRule(
                id=str(raw.get("id", f"rule{i}")),
                groups=[[str(t) for t in g] for g in groups],
                exempt=[str(t) for t in raw.get("exempt", [])],
            )
        )

    def _num_map(section: str, defaults: dict[str, float]) -> dict[str, float]:
        out = dict(defaults)
        src = data.get("thresholds", {}).get(section, {}) if section in ("pass", "grey") else data.get("weights", {})
        for k, v in src.items():
            try:
                out[str(k)] = float(v)
            except (TypeError, ValueError) as exc:
                raise ConfigError(
                    f"{path}: non-numeric value for {section}.{k}={v!r} (usually a key placed after a [table] header)"
                ) from exc
        return out

    th_pass = _num_map("pass", _DEFAULT_TH_PASS)
    th_grey = _num_map("grey", _DEFAULT_TH_GREY)
    weights = _num_map("weights", _DEFAULT_WEIGHTS)
    return WordsConfig(
        domain=str(data.get("domain", "")),
        regions=[str(r) for r in data.get("regions", [])],
        board_keys=[str(b) for b in data.get("board_keys", [])],
        t0=[str(t) for t in tiers.get("t0", [])],
        t1=[str(t) for t in tiers.get("t1", [])],
        t2=[str(t) for t in tiers.get("t2", [])],
        boards={str(k): str(v) for k, v in data.get("boards", {}).items()},
        blacklist=blacklist,
        competitors=[str(c) for c in data.get("competitors", [])],
        policy_terms=[str(c) for c in data.get("policy_terms", [])],
        capital_terms=[str(c) for c in data.get("capital_terms", [])],
        site_priors={str(k): int(v) for k, v in data.get("site_priors", {}).items()},
        weights=weights,
        th_pass=th_pass,
        th_grey=th_grey,
        force_grey_body_weak=bool(data.get("force_grey_body_weak", True)),
        body_board_min_repeats=int(data.get("body_board_min_repeats", 3)),
        llm_domain_brief=str(data.get("llm_domain_brief", "")),
        llm_noise=[str(n) for n in data.get("llm_noise", [])],
    )


@dataclass
class NewsConfig:
    sources_path: Path
    words_path: Path
    sources: list[SourceConfig]
    words: WordsConfig

    def sources_for(self, region: str | None = None, *, enabled_only: bool = True) -> list[SourceConfig]:
        out = []
        for s in self.sources:
            if enabled_only and not s.enabled:
                continue
            if region and region.lower() not in {"all", "*"} and s.region != region.upper():
                continue
            out.append(s)
        return out


def load_config(
    sources: Path | str | None = None,
    words: Path | str | None = None,
) -> NewsConfig:
    base = default_config_dir()
    sources_path = Path(sources) if sources else base / "sources.toml"
    words_path = Path(words) if words else base / "words.toml"
    return NewsConfig(
        sources_path=sources_path,
        words_path=words_path,
        sources=load_sources(sources_path),
        words=load_words(words_path),
    )
