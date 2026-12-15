"""Conservative entity disambiguation preventing false merges of homonyms."""

from __future__ import annotations

from difflib import SequenceMatcher
import re
from typing import Any

from .models import new_id, normalize_identifier, normalize_name


def _extract_id_set(identifiers: list[dict[str, Any]] | None) -> dict[tuple[str, str], str]:
    """Map ``(id_type, jurisdiction) -> normalized_value``."""
    result: dict[tuple[str, str], str] = {}
    for ident in identifiers or []:
        if not isinstance(ident, dict):
            continue
        itype = str(ident.get("type") or "").strip().upper()
        val = normalize_identifier(str(ident.get("value") or ""))
        jur = str(ident.get("jurisdiction") or "").strip().upper()
        if itype and val:
            result[(itype, jur)] = val
    return result


def resolve_mentions(
    *,
    mentions: list[dict[str, Any]],
    existing_entities: list[dict[str, Any]],
    auto_merge_threshold: float = 0.98,
) -> dict[str, Any]:
    """Conservatively match mentions against existing entities.

    Rules (aligned with README Section 3.1):
      - Strong identifier match (same type + jurisdiction + value) without type conflict -> 0.99 (confirmed).
      - Strong identifier conflict (same type + jurisdiction, different value) -> rejected (do NOT merge).
      - Exact normalized name/alias + same type + matching jurisdiction -> 0.92 (probable).
      - Exact name + matching domain in context -> 0.95 (probable).
      - Natural person with name match only (no identifier/affiliation corroboration) -> capped at 0.55 (unresolved).
      - Fuzzy name similarity -> capped at 0.75 (unresolved).
    """
    resolutions: list[dict[str, Any]] = []
    warnings: list[str] = []

    for mention in mentions:
        mention_id = mention["mention_id"]
        name = str(mention["name"]).strip()
        m_norm = normalize_name(name)
        m_type = str(mention.get("entity_type") or "").strip().lower()
        m_context = str(mention.get("context") or "").lower()
        m_ids = _extract_id_set(mention.get("identifiers"))

        best_candidate: dict[str, Any] | None = None
        best_score = 0.0
        best_reasons: list[str] = []
        best_has_strong_match = False
        all_id_conflicts: list[str] = []

        for ent in existing_entities:
            e_type = str(ent.get("entity_type") or "").strip().lower()
            e_ids = _extract_id_set(ent.get("identifiers"))
            e_names = [normalize_name(n) for n in [ent["canonical_name"], *ent.get("aliases", [])] if n]
            e_domain = str(ent.get("domain") or "").lower()
            e_jur = str(ent.get("jurisdiction") or "").upper()

            score = 0.0
            reasons: list[str] = []
            conflicts: list[str] = []

            # 1. Check strong identifier overlap & conflict
            strong_match = False
            id_conflict = False
            for key, m_val in m_ids.items():
                if key in e_ids:
                    if e_ids[key] == m_val:
                        strong_match = True
                        reasons.append(f"strong_identifier_match:{key[0]}:{m_val}")
                    else:
                        id_conflict = True
                        conflicts.append(f"identifier_conflict:{ent['entity_id']}:{key[0]}:{m_val}!={e_ids[key]}")
                elif key[0] in {k[0] for k in e_ids} and key[0] in {"USCC", "LEI", "PATENT"}:
                    # Same strong identifier type with missing/wildcard jurisdiction -> check values
                    for ek, ev in e_ids.items():
                        if ek[0] == key[0] and (not ek[1] or not key[1] or ek[1] == key[1]):
                            if ev == m_val:
                                strong_match = True
                                reasons.append(f"strong_identifier_match:{key[0]}:{m_val}")
                            else:
                                id_conflict = True
                                conflicts.append(f"identifier_conflict:{ent['entity_id']}:{key[0]}:{m_val}!={ev}")

            if id_conflict:
                conflicts.append("blocked_by_identifier_conflict")
                # Always preserve identifier conflicts regardless of other candidates' scores.
                all_id_conflicts.extend(conflicts)
                continue

            if m_type and e_type and m_type != e_type:
                continue

            if strong_match:
                score = 0.99
            else:
                exact_name = m_norm in e_names
                if exact_name:
                    reasons.append("exact_normalized_name_or_alias_match")
                    if e_type == "person":
                        # Anti-homonym rule: never merge persons by name alone.
                        score = 0.55
                        if e_domain and e_domain in m_context:
                            score = 0.78
                            reasons.append("context_domain_overlap")
                        else:
                            reasons.append("person_name_only_no_auto_merge")
                    else:
                        score = 0.80
                        if e_domain and e_domain in m_context:
                            score = 0.95
                            reasons.append("exact_name_plus_domain_match")
                        elif e_jur and re.search(rf"(?<![A-Za-z0-9]){re.escape(e_jur.lower())}(?![A-Za-z0-9])", m_context):
                            score = 0.92
                            reasons.append("exact_name_plus_jurisdiction_context")
                else:
                    # Fuzzy match (always stays unresolved)
                    ratio = max((SequenceMatcher(None, m_norm, en).ratio() for en in e_names), default=0.0)
                    if ratio >= 0.75:
                        score = min(0.75, round(ratio * 0.82, 3))
                        reasons.append(f"fuzzy_name_similarity:{ratio:.2f}")

            if score > 0.0 and score > best_score:
                best_score = score
                best_candidate = ent
                best_reasons = reasons
                best_has_strong_match = strong_match

        # Enforce hard safety floor for natural persons lacking strong identifier corroboration
        effective_threshold = float(auto_merge_threshold)
        cand_type = (m_type or (best_candidate["entity_type"] if best_candidate else "")).lower()
        if cand_type == "person" and not best_has_strong_match:
            effective_threshold = max(0.95, effective_threshold)

        out_conflicts = list(dict.fromkeys(all_id_conflicts))
        if best_candidate is not None and best_has_strong_match and best_score >= effective_threshold:
            status = "confirmed"
            action = "auto_merge"
            matched_id = best_candidate["entity_id"]
            if out_conflicts:
                warnings.append(f"matched_with_other_entity_id_conflicts:{mention_id}")
        elif out_conflicts and not best_has_strong_match:
            status = "rejected"
            action = "do_not_merge_conflict"
            matched_id = None
            warnings.append(f"conflict_prevented_merge:{mention_id}")
        elif best_candidate is not None and best_score >= effective_threshold:
            status = "confirmed"
            action = "auto_merge"
            matched_id = best_candidate["entity_id"]
        elif best_candidate is not None and best_score >= 0.80:
            status = "probable"
            action = "review_required"
            matched_id = best_candidate["entity_id"]
        else:
            status = "unresolved"
            action = "create_candidate_or_hold"
            matched_id = best_candidate["entity_id"] if (best_candidate and best_score >= 0.55) else None

        # Avoid colliding suggested IDs for homonyms (especially persons lacking strong identifiers)
        id_seed = f"{m_type or 'other'}:{m_norm}"
        if (m_type == "person" or status in {"unresolved", "rejected"}) and not best_has_strong_match:
            id_seed = f"{id_seed}:{mention_id}:{m_context[:64]}"

        resolutions.append(
            {
                "mention_id": mention_id,
                "name": name,
                "entity_type": m_type or (best_candidate["entity_type"] if best_candidate else "other"),
                "matched_entity_id": matched_id,
                "suggested_new_entity_id": (
                    new_id("ENT", id_seed) if action != "auto_merge" else None
                ),
                "score": round(max(0.0, best_score), 4),
                "resolution_status": status,
                "action": action,
                "auto_merge_threshold": auto_merge_threshold,
                "match_reasons": best_reasons,
                "conflicts": out_conflicts,
            }
        )

    return {
        "resolutions": resolutions,
        "auto_merged_count": sum(1 for r in resolutions if r["action"] == "auto_merge"),
        "probable_count": sum(1 for r in resolutions if r["resolution_status"] == "probable"),
        "unresolved_count": sum(1 for r in resolutions if r["resolution_status"] == "unresolved"),
        "rejected_count": sum(1 for r in resolutions if r["resolution_status"] == "rejected"),
        "warnings": warnings,
    }
