"""Audio-first pacing planner, map-tier policy, and cumulative WAV AV-drift lock."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from src.paths import load_lock_spec

GEO_RE = re.compile(
    r"\b(new york|london|zurich|geneva|cayman|panama|dubai|singapore|hong kong|tokyo|taiwan|"
    r"china|india|mumbai|delhi|united states|u\.s\.|uk|britain|europe|russia|gibraltar|azores|"
    r"atlantic|pacific|border|port|strait|corridor|offshore|route|routed|wire|ship|sailed|"
    r"island|country|nation|continent|map|supply chain|global)\b",
    re.I,
)
NUM_RE = re.compile(
    r"(\$|€|£|₹|\d+\s*%|\b\d+(?:\.\d+)?\s*(?:x|m|b|k|million|billion|trillion|percent|bps|ms|gb|vram|tokens)\b|"
    r"\b(?:surge|jumped|dropped|collapsed|erased|doubled|tripled|revenue|profit|deficit|loss|drain|gap|cost|price|savings|benchmark|score)\b)",
    re.I,
)
DOC_RE = re.compile(
    r"\b(logbook|ledger|filing|indictment|memo|report|paper|arxiv|newspaper|article|headline|"
    r"court|sec|clause|contract|email|record|transcript|archive|patent|lawsuit|document|declassified)\b",
    re.I,
)
PERSON_RE = re.compile(
    r"\b(founder|ceo|captain|author|director|analyst|president|investigator|engineer|professor|keeper|witness)\b",
    re.I,
)

# Sanitized demo template pools (2 demo profiles; extend via config/local_lock_spec.json)
CHANNEL_POOLS: dict[str, dict[str, list[str]]] = {
    "archival_demo": {
        "graphs": [],
        "maps": ["archival_dark_relief_date_map", "archival_multi_nation_route_map"],
        "docs": ["archival_parchment_desk", "archival_press_spotlight", "archival_torn_clipping"],
        "heroes": [
            "archival_polaroid_board",
            "archival_portrait_dossier_split",
            "archival_collage_plate",
            "archival_verdict_freeze",
        ],
        "media": ["archival_film_gate", "archival_year_plate", "archival_broadcast_frame"],
    },
    "noir_telemetry_demo": {
        "graphs": [
            "telemetry_double_ledger_glitch",
            "telemetry_waterfall_chart",
            "telemetry_collapse_ecg",
            "telemetry_forfeiture_grid",
            "telemetry_wire_ticker",
        ],
        "maps": ["telemetry_corridor_map"],
        "docs": ["telemetry_document_loupe", "telemetry_redacted_slam"],
        "heroes": [
            "telemetry_node_cascade",
            "telemetry_evidence_board",
            "telemetry_indictment_wall",
            "telemetry_finale_plate",
        ],
        "media": [],
    },
}

MAP_POLICY: dict[str, dict[str, Any]] = {
    "archival_demo": {"role": "major", "max_uses": 3, "min_gap": 16, "require_geo": True},
    "noir_telemetry_demo": {"role": "major", "max_uses": 3, "min_gap": 16, "require_geo": True},
    "default": {"role": "occasional", "max_uses": 1, "min_gap": 40, "require_geo": True},
}

# Non-repeating framing styles per profile (archival_demo disallows full-bleed photo BG)
CHANNEL_FRAMES: dict[str, tuple[str, ...]] = {
    "archival_demo": (
        "felt_right_taped_frame",
        "walnut_left_print",
        "diptych_two_prints",
        "three_print_archive_row",
        "overlapping_polaroids",
        "torn_clipping_on_felt",
        "oval_dossier_medallion",
        "split_caption_plate",
    ),
    "noir_telemetry_demo": (
        "obsidian_plate_right",
        "obsidian_plate_left",
        "evidence_scan_inset",
        "split_telemetry_frame",
        "wireframe_dossier_card",
        "diptych_compare_plates",
        "redacted_exhibit_strip",
        "zoom_crop_grid_card",
    ),
    "default": (
        "framed_right_card",
        "framed_left_card",
        "split_stat_panel",
        "inset_archival_plate",
        "diptych_two_up",
        "duotone_callout_frame",
        "corner_badge_crop",
        "pan_scrim_card",
    ),
}


def _allow_fullbleed_for(channel_key: str) -> bool:
    spec = load_lock_spec()
    ch_spec = (spec.get("channels") or {}).get(channel_key, {})
    if "allow_fullbleed_photo_bg" in ch_spec:
        return bool(ch_spec["allow_fullbleed_photo_bg"])
    return channel_key != "archival_demo"


def classify_beat_intent(sc: dict[str, Any]) -> str:
    if str(sc.get("person_name") or "").strip():
        return "person"
    txt = f"{sc.get('narration','')} {sc.get('headline','')} {sc.get('kicker','')} {sc.get('media_query','')}"
    if GEO_RE.search(txt):
        return "geo"
    if str(sc.get("stat_value") or sc.get("stat_number") or "").strip() or NUM_RE.search(txt):
        return "data"
    if DOC_RE.search(txt):
        return "doc"
    if PERSON_RE.search(txt):
        return "person"
    return "scene"


def lock_subbeat_durations_to_wavs(
    wav_durs: list[float],
    sub_weights: list[list[float]],
    fps: int = 24,
) -> list[list[float]]:
    """
    Guarantees cumulative frame-exact sync between TTS WAV clips and visual cuts.
    Prevents rounding drift across 10-15 min episodes (target max error <= 1 frame / <= 0.05s).
    """
    if len(wav_durs) != len(sub_weights):
        raise ValueError("wav_durs and sub_weights length mismatch")
    out: list[list[float]] = []
    cum_wav_sec = 0.0
    cum_frames = 0
    for wd, weights in zip(wav_durs, sub_weights):
        cum_wav_sec += max(0.04, float(wd))
        target_cum_frames = max(cum_frames + len(weights), int(round(cum_wav_sec * fps)))
        total_frames_for_wav = target_cum_frames - cum_frames
        w_sum = sum(max(0.01, float(w)) for w in weights) or float(len(weights))
        assigned: list[int] = []
        used = 0
        for idx, w in enumerate(weights):
            if idx == len(weights) - 1:
                fr = max(1, total_frames_for_wav - used)
            else:
                fr = max(1, int(round(total_frames_for_wav * (max(0.01, float(w)) / w_sum))))
                max_here = total_frames_for_wav - used - (len(weights) - 1 - idx)
                fr = min(fr, max(1, max_here))
            assigned.append(fr)
            used += fr
        cum_frames += sum(assigned)
        out.append([round(fr / fps, 6) for fr in assigned])
    return out


def enforce_no_loop_plan(
    scenes: list[dict[str, Any]],
    channel_key: str,
    target_minutes: float = 10.0,
    max_graph_uses: int = 2,
    graph_min_gap: int = 18,
    doc_max_uses: int = 2,
    doc_min_gap: int = 18,
    allowed_override: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    pool = CHANNEL_POOLS.get(channel_key, CHANNEL_POOLS["noir_telemetry_demo"])
    mpol = MAP_POLICY.get(channel_key, MAP_POLICY["default"])
    frames = CHANNEL_FRAMES.get(channel_key, CHANNEL_FRAMES["default"])
    allow_fullbleed = _allow_fullbleed_for(channel_key)

    def _filt(items: list[str]) -> list[str]:
        if allowed_override is None:
            return list(items)
        return [x for x in items if x in allowed_override]

    graphs = _filt(pool["graphs"])
    maps = _filt(pool["maps"])
    docs = _filt(pool["docs"])
    heroes = _filt(pool["heroes"])

    g_set, m_set, d_set, h_set = set(graphs), set(maps), set(docs), set(heroes)
    hero_max = 1 if target_minutes <= 12.0 else 2
    hero_gap = 30

    uses: Counter[str] = Counter()
    last_idx: dict[str, int] = {}
    pair_hist: set[tuple[str, str]] = set()
    recent_tmpls: list[str] = []
    recent_frames: list[str] = []
    frame_cursor = 0
    reroutes = 0
    out: list[dict[str, Any]] = []

    def _eligible(t: str, i: int, intent: str) -> bool:
        if not t or t == (recent_tmpls[-1] if recent_tmpls else None):
            return False
        if recent_tmpls and (recent_tmpls[-1], t) in pair_hist and t != "framed_media_beat":
            return False
        if t in g_set:
            return uses[t] < max_graph_uses and (t not in last_idx or i - last_idx[t] >= graph_min_gap)
        if t in m_set:
            if mpol["require_geo"] and intent != "geo":
                return False
            total_maps = sum(uses[mm] for mm in maps)
            return total_maps < mpol["max_uses"] and (t not in last_idx or i - last_idx[t] >= mpol["min_gap"])
        if t in d_set:
            return uses[t] < doc_max_uses and (t not in last_idx or i - last_idx[t] >= doc_min_gap)
        if t in h_set:
            return uses[t] < hero_max and (t not in last_idx or i - last_idx[t] >= hero_gap)
        return t == "framed_media_beat"

    def _pick_from(cands: list[str], i: int, intent: str) -> str | None:
        ordered = sorted(cands, key=lambda x: (uses[x], last_idx.get(x, -999)))
        for c in ordered:
            if _eligible(c, i, intent):
                return c
        return None

    def _next_frame() -> str:
        nonlocal frame_cursor
        for _ in range(len(frames)):
            fr = frames[frame_cursor % len(frames)]
            frame_cursor += 1
            if fr not in recent_frames[-3:]:
                return fr
        return frames[frame_cursor % len(frames)]

    for i, raw in enumerate(scenes):
        sc = dict(raw)
        intent = classify_beat_intent(sc)
        req = str(sc.get("template") or sc.get("module") or "").strip().lower()
        chosen: str | None = None

        if req in (g_set | m_set | d_set | h_set) and _eligible(req, i, intent):
            chosen = req
        else:
            if intent == "geo":
                chosen = _pick_from(maps, i, intent)
            elif intent == "data":
                chosen = _pick_from(graphs, i, intent) or _pick_from(docs, i, intent)
            elif intent == "doc":
                chosen = _pick_from(docs, i, intent)
            elif (
                intent == "person"
                and "archival_portrait_dossier_split" in h_set
                and _eligible("archival_portrait_dossier_split", i, intent)
            ):
                chosen = "archival_portrait_dossier_split"
            if chosen is None and req in (g_set | m_set | d_set | h_set):
                chosen = _pick_from(heroes, i, intent)
            if chosen != req:
                reroutes += 1

        frame_style = ""
        is_media_overflow = False
        if chosen is None:
            chosen = "framed_media_beat"
            frame_style = _next_frame()
            is_media_overflow = True

        variant = "alt_flip" if (chosen != "framed_media_beat" and uses[chosen] >= 1) else "primary"
        if recent_tmpls and chosen != "framed_media_beat":
            pair_hist.add((recent_tmpls[-1], chosen))
        uses[chosen] += 1
        last_idx[chosen] = i
        recent_tmpls.append(chosen)
        if frame_style:
            recent_frames.append(frame_style)

        sc["template"] = chosen
        sc["sync_intent"] = intent
        sc["visual_variant"] = variant
        sc["is_media_backbone"] = is_media_overflow
        if frame_style:
            sc["media_frame"] = frame_style
        if not allow_fullbleed:
            sc["allow_fullbleed_photo_bg"] = False
        out.append(sc)

    graph_counts = {t: uses[t] for t in graphs if uses[t]}
    map_counts = {t: uses[t] for t in maps if uses[t]}
    doc_counts = {t: uses[t] for t in docs if uses[t]}
    hero_counts = {t: uses[t] for t in heroes if uses[t]}
    consec_gfx = sum(
        1 for a, b in zip(recent_tmpls, recent_tmpls[1:]) if a == b and a != "framed_media_beat"
    )
    consec_frames = sum(1 for a, b in zip(recent_frames, recent_frames[1:]) if a == b)
    report = {
        "channel": channel_key,
        "total_beats": len(out),
        "media_backbone_pct": round(100.0 * uses["framed_media_beat"] / max(1, len(out)), 1),
        "max_graph_uses": max(graph_counts.values(), default=0),
        "total_map_uses": sum(map_counts.values()),
        "map_cap": mpol["max_uses"],
        "consec_graphic_dupes": consec_gfx,
        "consec_frame_dupes": consec_frames,
        "reroutes": reroutes,
        "graph_counts": graph_counts,
        "map_counts": map_counts,
        "doc_counts": doc_counts,
        "hero_counts": hero_counts,
    }
    return out, report


if __name__ == "__main__":
    print("=== 15-MIN (225-BEAT) AUDIO-SYNC + MAP-RULE + ANTI-LOOP TEST ===")
    narr_samples = [
        "Cargo routed from offshore ports through Zurich and Singapore.",
        "Revenue surged 420% from twelve million to sixty-two million dollars.",
        "The declassified filing memo contradicted the internal audit ledger.",
        "Investigator reviewed the final harbor logbook entry.",
        "Inside the empty warehouse, every shipping crate sat untouched.",
    ]
    wav_durs = [3.65 + (i % 7) * 0.21 for i in range(225)]
    sub_weights = [[1.0] if i % 4 else [0.55, 0.45] for i in range(225)]
    locked_subs = lock_subbeat_durations_to_wavs(wav_durs, sub_weights, fps=24)
    drift = abs(sum(sum(g) for g in locked_subs) - sum(wav_durs))
    assert drift < 0.05, f"AV drift too large: {drift:.4f}s"
    print(f"[SYNC OK] 225 wav clips -> total AV drift = {drift:.4f}s (limit < 0.0500s)")

    for ch, loop3 in [
        (
            "archival_demo",
            ["archival_dark_relief_date_map", "archival_parchment_desk", "archival_polaroid_board"],
        ),
        (
            "noir_telemetry_demo",
            ["telemetry_double_ledger_glitch", "telemetry_waterfall_chart", "telemetry_corridor_map"],
        ),
    ]:
        sb = [
            {"id": i, "template": loop3[i % 3], "narration": narr_samples[i % len(narr_samples)]}
            for i in range(225)
        ]
        _, rep = enforce_no_loop_plan(sb, ch, target_minutes=15.0)
        assert rep["max_graph_uses"] <= 2, f"{ch}: graph cap violated"
        assert rep["total_map_uses"] <= rep["map_cap"], f"{ch}: map cap violated"
        assert rep["consec_graphic_dupes"] == 0 and rep["consec_frame_dupes"] == 0
        print(
            f"  [PASS] {ch:<20} | maps={rep['total_map_uses']}/{rep['map_cap']} | "
            f"max_graph={rep['max_graph_uses']}x | media_backbone={rep['media_backbone_pct']:4.1f}% | "
            "consec_dupes=0"
        )
