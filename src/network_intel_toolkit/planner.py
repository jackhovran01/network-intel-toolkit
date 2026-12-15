"""Algorithm-driven frontier planner, priority scoring formula, and stopping conditions."""

from __future__ import annotations

from typing import Any

from .models import DEFAULT_PRIORITY_WEIGHTS, new_id


def compute_priority(
    factors: dict[str, float],
    cost_norm: float,
    weights: dict[str, float] | None = None,
) -> float:
    """Apply the README Section 6 priority heuristic.

    priority = sum(w_i * factor_i) / (0.5 + cost_norm)
    NOTE: This is a retrieval scheduling heuristic, NOT a probability or confidence score.
    """
    w = dict(DEFAULT_PRIORITY_WEIGHTS)
    if weights:
        for k, v in weights.items():
            if k in w:
                w[k] = max(0.0, min(1.0, float(v)))
    numerator = sum(w[k] * max(0.0, min(1.0, float(factors.get(k, 0.0)))) for k in w)
    denom = 0.5 + max(0.0, min(1.0, float(cost_norm)))
    return round(numerator / denom, 4)


def evaluate_stopping_conditions(
    *,
    case_record: dict[str, Any],
    round_metrics: list[dict[str, Any]],
    pending_high_priority_tasks: int,
    low_delta_threshold: int = 1,
    consecutive_low_rounds: int = 2,
) -> dict[str, Any]:
    """Evaluate stopping conditions from README Section 5."""
    reasons: list[str] = []
    used = int(case_record.get("tool_calls_used", 0))
    budget = int(case_record.get("tool_call_budget", 100))
    current_round = int(case_record.get("current_round", 0))
    max_rounds = int(case_record.get("max_rounds", 5))

    if used >= budget:
        reasons.append(f"tool_call_budget_exhausted ({used}/{budget})")
    if current_round >= max_rounds:
        reasons.append(f"max_rounds_reached ({current_round}/{max_rounds})")
    if pending_high_priority_tasks == 0 and current_round >= 1:
        reasons.append("no_actionable_high_priority_frontier_tasks")

    if len(round_metrics) >= consecutive_low_rounds:
        tail = round_metrics[-consecutive_low_rounds:]
        deltas = [
            int(m.get("new_entities", 0)) + int(m.get("new_verified_claims", 0)) + int(m.get("new_events", 0))
            for m in tail
        ]
        if all(d < low_delta_threshold for d in deltas):
            reasons.append(
                f"low_marginal_gain_for_{consecutive_low_rounds}_consecutive_rounds (deltas={deltas}, threshold={low_delta_threshold})"
            )

    return {
        "should_stop": bool(reasons),
        "stop_reasons": reasons,
        "budget_remaining": max(0, budget - used),
        "rounds_remaining": max(0, max_rounds - current_round),
    }


def plan_frontier_tasks(
    *,
    case_record: dict[str, Any],
    core_entity_id: str,
    entities: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    analysis_runs: list[dict[str, Any]],
    gaps: list[dict[str, Any]],
    existing_tasks: list[dict[str, Any]],
    round_metrics: list[dict[str, Any]],
    events: list[dict[str, Any]] | None = None,
    analysis_run_ids: list[str] | None = None,
    gap_ids: list[str] | None = None,
    max_tasks: int = 15,
    round_budget: int = 50,
    priority_weights: dict[str, float] | None = None,
    max_expansion_hops: int = 2,
) -> dict[str, Any]:
    """Convert graph analytics and detected gaps into ranked, bounded frontier tasks."""
    case_id = case_record["case_id"]
    next_round_num = int(case_record.get("current_round", 0)) + 1
    round_id = f"ROUND-{next_round_num:02d}"
    allowed_classes = case_record.get("allowed_source_classes") or [
        "official_registry", "procurement", "patent", "filing", "news", "web"
    ]
    time_range = case_record.get("time_range") or {}
    entity_map = {e["entity_id"]: e for e in entities}

    # Determine uncovered source classes for source_coverage_gap factor
    covered_classes = {s.get("source_class") for s in sources if s.get("access_status") in {"public", "authorized"}}
    uncovered_classes = [sc for sc in allowed_classes if sc not in covered_classes]
    global_cov_gap = len(uncovered_classes) / len(allowed_classes) if allowed_classes else 0.0

    # Select target analysis runs & gaps
    selected_runs = (
        [r for r in analysis_runs if r["analysis_run_id"] in set(analysis_run_ids)]
        if analysis_run_ids
        else (analysis_runs[-1:] if analysis_runs else [])
    )
    selected_gaps = (
        [g for g in gaps if g["gap_id"] in set(gap_ids)]
        if gap_ids
        else [g for g in gaps if g.get("status") == "open"]
    )

    def _task_dedup_key(trigger_type: str, targets: list[str], target_claim_id: str | None, target_event_id: str | None) -> tuple[Any, ...]:
        if target_claim_id:
            return (trigger_type, "claim", str(target_claim_id))
        if target_event_id:
            return (trigger_type, "event", str(target_event_id))
        return (trigger_type, "entities", tuple(sorted(targets)))

    executed_keys = {
        _task_dedup_key(
            str(t.get("trigger", {}).get("type") or ""),
            list(t.get("target_entity_ids", [])),
            t.get("trigger", {}).get("target_claim_id"),
            t.get("trigger", {}).get("target_event_id"),
        )
        for t in existing_tasks
        if t.get("status") in {"pending", "completed", "running"}
    }

    # Build quick lookup from graph analytics for dynamic priority factor calculation
    bfs_distances: dict[str, int] = {}
    btwn_map: dict[str, float] = {}
    if selected_runs:
        latest_res = selected_runs[-1].get("results", {})
        bfs_distances = dict(latest_res.get("typed_bfs", {}).get("distances", {}))
        btwn_map = dict(latest_res.get("betweenness", {}))
    max_btwn = max((float(v) for v in btwn_map.values() if v is not None), default=0.0)

    def _dynamic_core_relevance(targets: list[str]) -> float:
        if core_entity_id in targets:
            return 1.0
        dists = [bfs_distances[t] for t in targets if t in bfs_distances]
        if not dists:
            return 0.55
        best_d = min(dists)
        return round(max(0.4, 1.0 / (1.0 + 0.35 * best_d)), 3)

    def _dynamic_bridge_value(targets: list[str], fallback: float = 0.5) -> float:
        if max_btwn <= 0.0:
            return fallback
        vals = [float(btwn_map.get(t) or 0.0) / max_btwn for t in targets if t in btwn_map]
        return round(max(vals), 3) if vals else fallback

    candidates: list[dict[str, Any]] = []

    def push_task(
        *,
        task_prefix: str,
        target_entity_ids: list[str],
        trigger_type: str,
        algorithm: str,
        graph_projection: str,
        reason: str,
        query_intents: list[str],
        relation_types: list[str],
        source_classes: list[str],
        factors: dict[str, float],
        cost_norm: float,
        target_claim_id: str | None = None,
        target_event_id: str | None = None,
        tool_calls_budget: int = 8,
        docs_budget: int = 6,
        max_queries: int = 6,
    ) -> None:
        valid_targets = [eid for eid in target_entity_ids if eid in entity_map] or [core_entity_id]
        dedup_key = _task_dedup_key(trigger_type, valid_targets, target_claim_id, target_event_id)
        if dedup_key in executed_keys:
            return
        executed_keys.add(dedup_key)

        priority = compute_priority(factors, cost_norm, priority_weights)
        filtered_classes = [sc for sc in source_classes if sc in allowed_classes] or list(allowed_classes)
        id_seed = f"{round_id}:{trigger_type}:{','.join(sorted(valid_targets))}:{target_claim_id or ''}:{target_event_id or ''}"
        task_id = new_id(f"TASK-{task_prefix}", id_seed)
        trigger_obj: dict[str, Any] = {
            "type": trigger_type,
            "algorithm": algorithm,
            "graph_projection": graph_projection,
            "reason": reason,
        }
        if target_claim_id:
            trigger_obj["target_claim_id"] = target_claim_id
        if target_event_id:
            trigger_obj["target_event_id"] = target_event_id
        candidates.append(
            {
                "case_id": case_id,
                "round_id": round_id,
                "frontier_task_id": task_id,
                "target_entity_ids": valid_targets,
                "trigger": trigger_obj,
                "query_intents": query_intents,
                "relation_types": relation_types,
                "source_classes": filtered_classes,
                "languages": ["zh", "en"],
                "domains": [],
                "time_range": time_range,
                "max_results_per_query": 20,
                "max_queries": max_queries,
                "max_expansion_hops": max_expansion_hops,
                "success_criteria": [
                    "至少发现并保存一份可定位的原始来源，或明确记录目标来源无公开结果/不可访问",
                    "所有新增关系均关联 evidence_id",
                    "算法候选关系不得进入事实图",
                ],
                "budget": {"tool_calls": tool_calls_budget, "documents_to_fetch": docs_budget},
                "priority_score": priority,
                "priority_breakdown": {
                    "factors": factors,
                    "cost_norm": cost_norm,
                    "weights": priority_weights or DEFAULT_PRIORITY_WEIGHTS,
                    "semantics": "task_scheduling_heuristic_not_probability",
                },
                "status": "pending",
            }
        )

    # Round 1 initialization seed task around the fixed core entity if no analysis runs exist yet.
    if not selected_runs and not selected_gaps:
        core_name = case_record["core_name"]
        push_task(
            task_prefix="SEED",
            target_entity_ids=[core_entity_id],
            trigger_type="core_initialization_round1",
            algorithm="typed_seed_sweep",
            graph_projection="initial_core_only",
            reason=f"Round 1 围绕固定核心节点 {core_name} 按来源类别与关系类型执行一跳公开信息采集。",
            query_intents=[
                f"核实 {core_name} 的官方登记、注册标识、股权结构与关联企业",
                f"检索 {core_name} 的公开供应商、客户、采购与中标记录",
                f"检索 {core_name} 的公开专利、技术许可、项目合作与监管公告",
                f"检索 {core_name} 的澄清公告、诉讼或终止交易记录（反证）",
            ],
            relation_types=["OWNS", "SUPPLIES", "PURCHASES_FROM", "PARTICIPATES_IN", "FILED_PATENT", "ACQUIRED"],
            source_classes=list(allowed_classes),
            factors={
                "core_relevance": 1.0,
                "bridge_value": 0.5,
                "novelty": 1.0,
                "gap_severity": 0.9,
                "temporal_signal": 0.5,
                "source_coverage_gap": 1.0,
                "verifiability": 0.9,
            },
            cost_norm=0.4,
            tool_calls_budget=16,
            docs_budget=10,
            max_queries=10,
        )

    # Generate tasks from graph analysis runs
    for run in selected_runs:
        proj_label = str(run.get("projection", {}).get("projection_relation_types", "ALL"))
        res = run.get("results", {})

        # Bridge candidates (cross-community or top betweenness)
        for bc in run.get("bridge_candidates", [])[:5]:
            eid = bc["entity_id"]
            if eid == core_entity_id or eid not in entity_map:
                continue
            label = entity_map[eid]["canonical_name"]
            push_task(
                task_prefix="BRIDGE",
                target_entity_ids=[eid],
                trigger_type="cross_community_bridge_candidate",
                algorithm="betweenness_plus_community_boundary",
                graph_projection=proj_label,
                reason=f"实体 '{label}' 在已观察图中连接社群 {bc['adjacent_communities']}；用于确定检索优先级，不证明存在未披露交易。",
                query_intents=[
                    f"查找 {label} 参与的其他公开项目及项目角色",
                    f"查找 {label} 的公开供应商、客户和服务商记录",
                    f"查找 {label} 与相关方共同参与的公开技术活动或原始公告",
                ],
                relation_types=["PARTICIPATES_IN", "SUPPLIES", "PURCHASES_FROM", "COLLABORATES_WITH", "LICENSES"],
                source_classes=["official_registry", "procurement", "patent", "filing", "news"],
                factors={
                    "core_relevance": _dynamic_core_relevance([eid]),
                    "bridge_value": max(0.65, _dynamic_bridge_value([eid], 0.90)),
                    "novelty": 0.75,
                    "gap_severity": 0.70,
                    "temporal_signal": 0.45,
                    "source_coverage_gap": global_cov_gap,
                    "verifiability": 0.85,
                },
                cost_norm=0.35,
            )

        # Articulation points
        for ap in res.get("articulation_points", [])[:4]:
            eid = ap["entity_id"]
            if eid not in entity_map:
                continue
            label = entity_map[eid]["canonical_name"]
            push_task(
                task_prefix="ARTIC",
                target_entity_ids=[eid],
                trigger_type="articulation_point_fragility",
                algorithm="articulation_points",
                graph_projection=proj_label,
                reason=f"实体 '{label}' 为无向投影上的割点；需核查是否存在替代路径、其他中介或缺失主体。",
                query_intents=[
                    f"检索 {label} 的上下游替代主体、子公司及关联项目",
                    f"核实 {label} 在相关供应链/项目中的正式角色",
                ],
                relation_types=["OWNS", "SUPPLIES", "PURCHASES_FROM", "PARTICIPATES_IN"],
                source_classes=["official_registry", "procurement", "filing"],
                factors={
                    "core_relevance": _dynamic_core_relevance([eid]),
                    "bridge_value": max(0.65, _dynamic_bridge_value([eid], 0.85)),
                    "novelty": 0.65,
                    "gap_severity": 0.75,
                    "temporal_signal": 0.40,
                    "source_coverage_gap": global_cov_gap,
                    "verifiability": 0.80,
                },
                cost_norm=0.30,
            )

        # Link prediction candidates (adamic_adar / resource_allocation / common_neighbors)
        for algo_name in ("adamic_adar", "resource_allocation", "common_neighbors"):
            for item in res.get(algo_name, [])[:3]:
                u, v = item["source_entity_id"], item["target_entity_id"]
                if u not in entity_map or v not in entity_map:
                    continue
                un, vn = entity_map[u]["canonical_name"], entity_map[v]["canonical_name"]
                push_task(
                    task_prefix="LINK",
                    target_entity_ids=[u, v],
                    trigger_type="link_prediction_candidate",
                    algorithm=algo_name,
                    graph_projection=proj_label,
                    reason=f"算法 {algo_name}（得分 {item['score']}，仅作优先级提示而非概率）提示 '{un}' 与 '{vn}' 存在共享邻居路径 {item.get('triggering_paths')}。",
                    query_intents=[
                        f"定向检索 '{un}' 与 '{vn}' 是否存在公开合作、采购、供应、许可或共同项目公告",
                        f"寻找否定 '{un}' 与 '{vn}' 直接关系的澄清或独立报道",
                    ],
                    relation_types=["SUPPLIES", "PURCHASES_FROM", "COLLABORATES_WITH", "LICENSES", "PARTICIPATES_IN"],
                    source_classes=["procurement", "filing", "patent", "news", "web"],
                    factors={
                        "core_relevance": _dynamic_core_relevance([u, v]),
                        "bridge_value": _dynamic_bridge_value([u, v], 0.70),
                        "novelty": 0.85,
                        "gap_severity": 0.72,
                        "temporal_signal": 0.40,
                        "source_coverage_gap": global_cov_gap,
                        "verifiability": 0.80,
                    },
                    cost_norm=0.30,
                )

    # Generate tasks from open gaps (include target_claim_id / target_event_id & event titles!)
    event_map = {ev["event_id"]: ev for ev in events} if events else {}
    for gap in selected_gaps:
        gtype = gap["gap_type"]
        sev = float(gap["severity"])
        targets = gap.get("target_entity_ids") or [core_entity_id]
        target_claim_id = gap.get("target_claim_id")
        target_event_id = gap.get("target_event_id")
        names = [entity_map[t]["canonical_name"] for t in targets if t in entity_map] or [case_record["core_name"]]
        if gtype == "missing_evidence":
            classes = ["official_registry", "filing", "procurement", "patent", "news"]
            intents = [
                f"{' '.join(names)} 公告 备案",
                f"{' '.join(names)} 澄清 否认 终止",
            ]
        elif gtype == "missing_role":
            missing_roles = gap.get("details", {}).get("missing_roles", [])
            ev_title = event_map.get(target_event_id, {}).get("title") or target_event_id or ""
            role_label = " ".join(missing_roles)
            classes = ["procurement", "filing", "official_registry", "news"]
            intents = [f"{ev_title} {role_label} 公告".strip()]
        elif gtype == "missing_time":
            classes = ["filing", "procurement", "official_registry", "archive", "news"]
            intents = [f"{' '.join(names)} 日期 生效 时间"]
        elif gtype == "missing_entity":
            classes = ["official_registry", "filing", "patent", "web"]
            intents = [f"{' '.join(names)} 统一社会信用代码 注册"]
        else:
            classes = ["procurement", "patent", "filing", "news"]
            intents = [f"{' '.join(names)} 合作 供应 采购"]

        push_task(
            task_prefix="GAP",
            target_entity_ids=targets,
            target_claim_id=target_claim_id,
            target_event_id=target_event_id,
            trigger_type=f"gap_{gtype}",
            algorithm="information_gap_detector",
            graph_projection="multi_layer_gap_audit",
            reason=gap["description"],
            query_intents=intents,
            relation_types=["OWNS", "SUPPLIES", "PURCHASES_FROM", "PARTICIPATES_IN", "ACQUIRED", "COLLABORATES_WITH"],
            source_classes=classes,
            factors={
                "core_relevance": _dynamic_core_relevance(targets),
                "bridge_value": _dynamic_bridge_value(targets, 0.50),
                "novelty": 0.60,
                "gap_severity": sev,
                "temporal_signal": 0.55 if gtype == "missing_time" else 0.45,
                "source_coverage_gap": max(0.35, global_cov_gap),
                "verifiability": 0.85,
            },
            cost_norm=0.25 if gtype == "missing_evidence" else (0.28 if gtype == "missing_role" else 0.35),
            tool_calls_budget=6,
            docs_budget=4,
            max_queries=4,
        )

    # Rank and pack tasks inside round_budget & max_tasks
    candidates.sort(key=lambda t: (-t["priority_score"], t["frontier_task_id"]))
    selected_tasks: list[dict[str, Any]] = []
    spent_budget = 0
    for task in candidates:
        if len(selected_tasks) >= max_tasks:
            break
        cost = int(task["budget"]["tool_calls"])
        if spent_budget + cost > round_budget and selected_tasks:
            continue
        selected_tasks.append(task)
        spent_budget += cost

    stopping = evaluate_stopping_conditions(
        case_record=case_record,
        round_metrics=round_metrics,
        pending_high_priority_tasks=sum(1 for t in selected_tasks if t["priority_score"] >= 0.45),
    )

    return {
        "round_id": round_id,
        "planned_tasks": selected_tasks,
        "total_planned_tool_calls": spent_budget,
        "round_budget": round_budget,
        "uncovered_source_classes": uncovered_classes,
        "stopping_evaluation": stopping,
    }
