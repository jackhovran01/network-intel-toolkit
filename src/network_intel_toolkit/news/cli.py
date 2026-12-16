"""``netintel news`` subcommands — the callable surface of the pipeline."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

from .config import default_config_dir, load_config
from .contract import set_enums
from .digest import render_digest
from .fetch import collect_source, default_transport, preflight_source
from .pipeline import ingest_contract_csv, run_pipeline
from .store import GateError, NewsStore
from .window import compute_window

__all__ = ["add_news_parser", "run_news"]


def add_news_parser(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("news", help="行业新闻管线：采集 → 判定 → 闸门入库 → 检索/日报/自检")
    n = p.add_subparsers(dest="news_cmd", required=True)

    p_init = n.add_parser("init", help="在指定目录生成 sources.toml / words.toml 配置骨架")
    p_init.add_argument("--dir", default="newsconf", help="输出目录（默认 ./newsconf）")

    p_pf = n.add_parser("preflight", help="逐源探测：状态码 + 条数 + 日期解析率 → OK/DEGRADED/DEAD")
    p_pf.add_argument("--sources", default=None, help="sources.toml 路径（默认内置）")
    p_pf.add_argument("--words", default=None, help="words.toml 路径（默认内置）")
    p_pf.add_argument("--region", default="all", choices=["all", "CN", "OVERSEAS"], help="只测某个区域的源")

    p_run = n.add_parser("run", help="跑一个完整批次（窗口 → 采集 → 漏斗 → 闸门 → 报告）")
    p_run.add_argument("--sources", default=None)
    p_run.add_argument("--words", default=None)
    p_run.add_argument("--db", default="news.db")
    p_run.add_argument("--date", default=None, help="开工日 YYYY-MM-DD（默认今天）")
    p_run.add_argument("--batch", default="2300", choices=["2300", "0500"])
    p_run.add_argument("--region", default="all", choices=["all", "CN", "OVERSEAS"])
    p_run.add_argument("--apply", action="store_true", help="真写库（默认干跑，只过 G1–G3）")
    p_run.add_argument("--workdir", default=None, help="落盘审计产物目录（候选 CSV + 日报）")
    p_run.add_argument("--no-llm", action="store_true", help="禁用 LLM，纯规则补字段")
    p_run.add_argument("--max-shells", type=int, default=5, help="G2 空壳阈值（默认 5）")

    p_csv = n.add_parser("ingest-csv", help="把外部 14 列 CSV（如 12 路子代理产出）过闸入库")
    p_csv.add_argument("csv_path")
    p_csv.add_argument("--db", default="news.db")
    p_csv.add_argument("--words", default=None)
    p_csv.add_argument("--apply", action="store_true")
    p_csv.add_argument("--batch-id", default="csv")
    p_csv.add_argument("--max-shells", type=int, default=5)

    p_s = n.add_parser("search", help="检索已入库的行业动态")
    p_s.add_argument("query", nargs="?", default="", help="关键词（标题/主体/关键词/摘要模糊匹配）")
    p_s.add_argument("--db", default="news.db")
    p_s.add_argument("--days", type=int, default=None, help="最近 N 天")
    p_s.add_argument("--since", default=None, help="起始事件日 YYYY-MM-DD")
    p_s.add_argument("--board", default=None)
    p_s.add_argument("--grade", default=None, choices=["A", "B"])
    p_s.add_argument("--limit", type=int, default=30)

    p_d = n.add_parser("digest", help="生成 Markdown 日报/周报")
    p_d.add_argument("--db", default="news.db")
    p_d.add_argument("--days", type=int, default=7)
    p_d.add_argument("--since", default=None)
    p_d.add_argument("--title", default="行业动态日报")
    p_d.add_argument("--out", default=None, help="输出文件（默认打印到 stdout）")

    p_c = n.add_parser("selfcheck", help="跑完必查：超窗/日期分布/空板块/基线区间/零产出源")
    p_c.add_argument("--db", default="news.db")
    p_c.add_argument("--from", dest="date_from", default=None, help="窗口起日")
    p_c.add_argument("--to", default=None, help="窗口止日")
    p_c.add_argument("--min", dest="exp_min", type=int, default=None, help="总量基线下限")
    p_c.add_argument("--max", dest="exp_max", type=int, default=None, help="总量基线上限")
    p_c.add_argument("--sources", default=None, help="sources.toml（用于检查零产出源）")

    p_l = n.add_parser("list-db", help="列出库内条数与按板块/等级分布")
    p_l.add_argument("--db", default="news.db")


def _print(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def run_news(args: argparse.Namespace) -> int:
    cmd = args.news_cmd

    if cmd == "init":
        out = Path(args.dir)
        out.mkdir(parents=True, exist_ok=True)
        src = default_config_dir()
        for name in ("sources.toml", "words.toml"):
            shutil.copyfile(src / name, out / name)
        print(f"已生成 {out / 'sources.toml'} 与 {out / 'words.toml'} —— 按需修改后用 --sources/--words 指向它们")
        return 0

    if cmd == "preflight":
        cfg = load_config(args.sources, args.words)
        set_enums(cfg.words.board_keys, cfg.words.regions)
        transport = default_transport()
        results = []
        for s in cfg.sources_for(None if args.region == "all" else args.region, enabled_only=False):
            res = preflight_source(s, transport)
            results.append(res)
            feed = f"  feed={res['discovered_feed']}" if res.get("discovered_feed") else ""
            print(
                f"[{res['verdict']:8s}] {res['site']:24s} {res['region']:8s} status={res['status']} "
                f"items={res['items']} date_rate={res['date_parse_rate']} note={res['note']}{feed}"
            )
        dead = sum(1 for r in results if r["verdict"] == "DEAD")
        deg = sum(1 for r in results if r["verdict"] == "DEGRADED")
        print(f"--- 合计 {len(results)} 源：OK {len(results) - dead - deg} / DEGRADED {deg} / DEAD {dead}")
        return 0 if dead == 0 else 2

    if cmd == "run":
        try:
            report = run_pipeline(
                sources_path=args.sources,
                words_path=args.words,
                db_path=args.db,
                day=args.date,
                batch=args.batch,
                region=args.region,
                apply=args.apply,
                workdir=args.workdir,
                use_llm=not args.no_llm,
                max_shells=args.max_shells,
            )
        except GateError as exc:
            print(f"GATE STOP {exc}", file=sys.stderr)
            return 3
        print(report.closeout())
        if report.gate_error:
            print(f"GATE STOP {report.gate_error}", file=sys.stderr)
            return 3
        if not args.apply:
            print("（干跑：未写库。确认无误后加 --apply）")
        return 0

    if cmd == "ingest-csv":
        try:
            rep = ingest_contract_csv(
                args.csv_path,
                db_path=args.db,
                words_path=args.words,
                apply=args.apply,
                batch_id=args.batch_id,
                max_shells=args.max_shells,
            )
        except GateError as exc:
            print(f"GATE STOP {exc}", file=sys.stderr)
            return 3
        _print(rep)
        return 0

    if cmd == "search":
        store = NewsStore(args.db)
        try:
            rows = store.search(
                args.query,
                days=args.days,
                since=args.since,
                board=args.board,
                grade=args.grade,
                limit=args.limit,
            )
        finally:
            store.close()
        if not rows:
            print("（无结果——先 run --apply，或用 selfcheck 判断是否跑空）")
            return 0
        for r in rows:
            print(
                f"[{r['score']:>3}] {r['event_date']} {r['board']:6s} {r['title']} "
                f"({r['source_name']},{r['source_grade']}) {r['source_url']}"
            )
        print(f"--- {len(rows)} 条")
        return 0

    if cmd == "digest":
        store = NewsStore(args.db)
        try:
            since = args.since or datetime.now().strftime("%Y-%m-%d")
            if args.since is None and args.days:
                from datetime import timedelta

                since = (datetime.now() - timedelta(days=args.days)).strftime("%Y-%m-%d")
            rows = store.recent(since=since, limit=500)
        finally:
            store.close()
        text = render_digest(
            [
                {
                    **r,
                    "source_name": r.get("source_name"),
                    "source_grade": r.get("source_grade"),
                    "source_url": r.get("source_url"),
                }
                for r in rows
            ],
            title=args.title,
            window=f"{since} 起（最近 {args.days} 天）",
        )
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"已写入 {args.out}（{len(rows)} 条）")
        else:
            print(text)
        return 0

    if cmd == "selfcheck":
        store = NewsStore(args.db)
        try:
            expected = None
            if args.sources:
                cfg = load_config(args.sources, None)
                expected = [s.name for s in cfg.sources_for()]
            out = store.selfcheck(
                window_from=args.date_from,
                window_to=args.to,
                expected_min=args.exp_min,
                expected_max=args.exp_max,
                expected_sources=expected,
            )
        finally:
            store.close()
        _print(out)
        return 0 if out["ok"] else 2

    if cmd == "list-db":
        store = NewsStore(args.db)
        try:
            total = store.counts()["total"]
            by_board = store.conn.execute(
                "SELECT board, COUNT(*) AS c FROM news_events GROUP BY board ORDER BY c DESC"
            ).fetchall()
            by_grade = store.conn.execute(
                "SELECT source_grade, COUNT(*) AS c FROM news_events GROUP BY source_grade"
            ).fetchall()
            by_track = store.conn.execute(
                "SELECT crawler_track, COUNT(*) AS c FROM news_events GROUP BY crawler_track ORDER BY c DESC LIMIT 20"
            ).fetchall()
        finally:
            store.close()
        _print(
            {
                "total": total,
                "by_board": {r["board"]: r["c"] for r in by_board},
                "by_grade": {r["source_grade"]: r["c"] for r in by_grade},
                "by_track": {r["crawler_track"]: r["c"] for r in by_track},
            }
        )
        return 0

    return 1
