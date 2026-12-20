from __future__ import annotations
import asyncio, inspect, json, os, re, shutil, subprocess, sys, time, traceback
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(ROOT))
STATE_PATH = ROOT / "studio_v2_state.json"
STATE_LOCK_TMP = ROOT / "studio_v2_state.tmp"

import src.orchestrator.build_episode as build_episode
import preflight_audit
import shorts_engine
import src.packaging.thumbnail_engine as thumbnail_engine
import make_channel_thumbnail
import src.packaging.youtube_uploader as youtube_uploader
try:
    import run_launch_5ch_overnight as launcher
except Exception:
    launcher = None


def _load_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_state(mutator) -> dict[str, Any]:
    data = _load_state()
    mutator(data)
    STATE_LOCK_TMP.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(str(STATE_LOCK_TMP), str(STATE_PATH))
    return data


def _update_job(**fields) -> None:
    def _m(d: dict[str, Any]) -> None:
        aj = d.setdefault("active_job", {})
        aj.update(fields)
        aj["heartbeat_ts"] = time.time()
    _save_state(_m)


def _tg_send(text: str, reply_markup: dict | None = None) -> None:
    tok, cid = build_episode._tg_creds()
    if not tok or not cid:
        return
    try:
        build_episode._tg_send_text(text, reply_markup=reply_markup)
    except Exception:
        pass


def _ffprobe_duration(mp4_path: Path) -> float:
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(mp4_path)],
            text=True, encoding="utf-8", errors="ignore",
        ).strip()
        return float(out)
    except Exception:
        return 0.0


def _repair_audio_loudness(mp4_path: Path) -> bool:
    if launcher and hasattr(launcher, "_repair_audio_loudness"):
        return bool(launcher._repair_audio_loudness(mp4_path))
    tmp_out = mp4_path.with_name(mp4_path.stem + "_loudnorm_tmp.mp4")
    res = subprocess.run(
        ["ffmpeg", "-y", "-i", str(mp4_path), "-c:v", "copy",
         "-af", "loudnorm=I=-14.0:TP=-1.5:LRA=9",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(tmp_out)],
        capture_output=True, text=True, encoding="utf-8", errors="ignore",
    )
    if res.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 5_000_000:
        shutil.move(str(tmp_out), str(mp4_path))
        return True
    tmp_out.unlink(missing_ok=True)
    return False


def _enforce_policy(channel_key: str, ep_dir: Path, sources: list[dict[str, Any]], min_m: int, max_m: int) -> None:
    if launcher and hasattr(launcher, "_enforce_dynamic_script_and_policy"):
        try:
            launcher._enforce_dynamic_script_and_policy(channel_key, ep_dir, sources, min_m, max_m)
        except Exception as e:
            print(f"[POLICY NOTE] {e}", flush=True)


def _generate_thumbs_and_pack(channel_key: str, ep_dir: Path, topic: str) -> dict[str, Any]:
    sb = json.loads((ep_dir / "storyboard.json").read_text(encoding="utf-8"))
    scenes = sb.get("scenes") or []
    ch_cfg = build_episode.load_channels().get(channel_key, {})
    ch_name = str(ch_cfg.get("name") or channel_key)

    stat = "$100M"
    for sc in scenes[:6]:
        sv = str(sc.get("stat_value") or "").strip()
        if sv and any(c.isdigit() for c in sv):
            stat = f"{sc.get('stat_prefix', '')}{sv}{sc.get('stat_suffix', '')}"
            break

    spec = {
        "topic": topic,
        "title": str(sb.get("title") or topic),
        "headline": str((scenes[0].get("headline") if scenes else "") or sb.get("title") or topic),
        "stat": stat,
    }

    # Try full 3-variant hybrid thumbnails if supported, fallback to prompts_only + thumb_v1
    try:
        sig = inspect.signature(thumbnail_engine.generate_thumbnail_variants)
        if "prompts_only" in sig.parameters:
            thumbnail_engine.generate_thumbnail_variants(ep_dir, channel_key, spec, prompts_only=False)
        else:
            thumbnail_engine.generate_thumbnail_variants(ep_dir, channel_key, spec)
    except Exception as e:
        print(f"[THUMB WARN] full variants fallback: {e}", flush=True)
        try:
            thumbnail_engine.generate_thumbnail_variants(ep_dir, channel_key, spec, prompts_only=True)
        except Exception:
            pass

    thumb_v1 = ep_dir / "thumb_v1.png"
    if not any((ep_dir / n).exists() for n in ("thumb_A.jpg", "thumb_A.png", "thumb_v1.png")):
        try:
            make_channel_thumbnail.generate_channel_thumbnail(channel_key, sb, ep_dir, thumb_v1, ch_name)
        except Exception as e:
            print(f"[THUMB_V1 WARN] {e}", flush=True)

    if launcher and hasattr(launcher, "_finalize_packaging_and_thumbs"):
        try:
            launcher._finalize_packaging_and_thumbs(channel_key, ep_dir, topic)
        except Exception as e:
            print(f"[PACK WARN] {e}", flush=True)

    return _collect_review_assets(ep_dir, sb, topic)


def _collect_review_assets(ep_dir: Path, sb: dict[str, Any], topic: str) -> dict[str, Any]:
    thumbs: dict[str, str] = {}
    scores: dict[str, str] = {}
    titles: list[str] = []

    pv = ep_dir / "package_variants.json"
    if pv.exists():
        try:
            pj = json.loads(pv.read_text(encoding="utf-8"))
            vars_list = pj.get("variants") if isinstance(pj, dict) else pj
            if isinstance(vars_list, dict):
                for k, v in vars_list.items():
                    if isinstance(v, dict):
                        t = str(v.get("title") or "").strip()
                        if t and t not in titles:
                            titles.append(t[:98])
                        sc = v.get("vision_score") or v.get("score")
                        if sc is not None:
                            scores[str(k).upper()] = str(sc)
            elif isinstance(vars_list, list):
                for i, v in enumerate(vars_list):
                    if isinstance(v, dict):
                        lbl = str(v.get("variant") or v.get("id") or "ABC"[min(i, 2)]).upper()
                        t = str(v.get("title") or "").strip()
                        if t and t not in titles:
                            titles.append(t[:98])
                        sc = v.get("vision_score") or v.get("score")
                        if sc is not None:
                            scores[lbl] = str(sc)
        except Exception:
            pass

    for lbl in ("A", "B", "C"):
        for ext in (".jpg", ".jpeg", ".png"):
            cand = ep_dir / f"thumb_{lbl}{ext}"
            if cand.exists() and cand.stat().st_size > 4000:
                thumbs[lbl] = str(cand)
                break
    if not thumbs:
        for nm in ("thumb_v1.png", "thumb_v1.jpg"):
            cand = ep_dir / nm
            if cand.exists() and cand.stat().st_size > 4000:
                thumbs["A"] = str(cand)
                break

    for t in [str(sb.get("title") or ""), *[str(x) for x in (sb.get("title_ideas") or [])], topic]:
        t = t.strip()[:98]
        if t and t not in titles:
            titles.append(t)
    titles = titles[:3]

    preview_sheet = ep_dir / "preview_sheet.jpg"
    preview_path = str(preview_sheet) if preview_sheet.exists() else (next(iter(thumbs.values()), ""))
    best_thumb = "A"
    best_score = -1.0
    for k, s in scores.items():
        if k in thumbs:
            m = re.search(r"\d+(?:\.\d+)?", s)
            if m and float(m.group(0)) > best_score:
                best_score = float(m.group(0))
                best_thumb = k
    if best_thumb not in thumbs and thumbs:
        best_thumb = next(iter(thumbs.keys()))

    return {
        "ep_dir": str(ep_dir),
        "preview_path": preview_path,
        "thumbs": thumbs,
        "scores": scores,
        "titles": titles,
        "selected_thumb": best_thumb,
        "selected_title_idx": 0,
        "selected_title": titles[0] if titles else topic[:98],
    }


def _set_wake(on: bool) -> None:
    if launcher and hasattr(launcher, "_set_wake_lock"):
        try:
            launcher._set_wake_lock(on)
        except Exception:
            pass


async def run_job(job_id: str) -> int:
    st = _load_state()
    job = st.get("active_job") or {}
    if not job or job.get("job_id") != job_id:
        print(f"[WORKER] Job {job_id} not found in state.", flush=True)
        return 1

    os.environ["SCRIPT_APPROVED"] = "1"
    os.environ["SKIP_DIRECT_TG"] = "1"
    os.environ.pop("TTS_CHAIN_OVERRIDE", None)

    ch = str(job["channel_key"])
    topic = str(job["topic"])
    mode = str(job.get("mode") or "manual")
    include_short = bool(job.get("include_short", True))
    resume_ep = str(job.get("ep_dir") or "").strip()

    ch_cfg = build_episode.load_channels().get(ch, {})
    min_m = int(ch_cfg.get("min_minutes") or 8)
    max_m = int(ch_cfg.get("max_minutes") or 14)
    target_m = int(ch_cfg.get("target_minutes") or min_m + 2)

    _set_wake(True)
    try:
        ep_dir_override = Path(resume_ep) if resume_ep and Path(resume_ep).exists() else None
        # Stage 1: Script & Research
        if ep_dir_override and (ep_dir_override / "storyboard.json").exists():
            ep_dir = ep_dir_override
            sources = []
            rs = ep_dir / "research_sources.json"
            if rs.exists():
                try:
                    sources = json.loads(rs.read_text(encoding="utf-8")).get("sources") or []
                except Exception:
                    sources = []
            _update_job(stage="Script & Research (resumed)", ep_dir=str(ep_dir))
        else:
            _update_job(stage="Script & Research", stage_idx=1)
            s1 = build_episode.generate_script_stage(
                ch, topic, target_m, force_regenerate=False, ep_dir_override=ep_dir_override
            )
            ep_dir = Path(s1["ep_dir"])
            sources = s1.get("sources") or []
            _enforce_policy(ch, ep_dir, sources, min_m, max_m)
            _update_job(ep_dir=str(ep_dir))

        # Stage 2-3: Voice + HyperFrames Visuals + Mux
        final_mp4 = ep_dir / "FINAL_UPLOAD_READY.mp4"
        if not (final_mp4.exists() and final_mp4.stat().st_size > 20_000_000):
            _update_job(stage="Voice / Visual Render", stage_idx=2, ep_dir=str(ep_dir))
            await build_episode.run_episode(ch, topic, target_m, debug_captions=False, ep_dir_override=ep_dir)
            _update_job(stage="Final Mux", stage_idx=4)
            final_mp4 = build_episode.mux_final_upload_ready(ep_dir, final_mp4)

        # Stage 4: Thumbnails & Packaging
        _update_job(stage="Thumbnails & Packaging", stage_idx=5)
        review = await asyncio.to_thread(_generate_thumbs_and_pack, ch, ep_dir, topic)

        # Stage 5: Optional 9:16 Short
        short_mp4: Path | None = None
        if include_short:
            _update_job(stage="9:16 Short Render", stage_idx=6)
            sr = await asyncio.to_thread(shorts_engine.generate_short, ep_dir, ch, target_seconds=45.0, whisper_captions=True)
            short_mp4 = Path(sr["video_path"])
            if float(sr.get("duration_s", 0.0)) < 25.0:
                sr = await asyncio.to_thread(shorts_engine.generate_short, ep_dir, ch, target_seconds=50.0, whisper_captions=True)
                short_mp4 = Path(sr["video_path"])

        # Stage 6: Preflight QA + Auto-Repair
        _update_job(stage="Preflight QA", stage_idx=7)
        ok_main, rows_main = await asyncio.to_thread(preflight_audit.run_audit, ep_dir, is_short=False, video_path=final_mp4.name)
        if not ok_main:
            if any("Audio Loudness" in r["check"] and r["status"] != "PASS" for r in rows_main):
                _update_job(stage="Auto-Repair: Loudness -14 LUFS")
                if await asyncio.to_thread(_repair_audio_loudness, final_mp4):
                    ok_main, rows_main = await asyncio.to_thread(preflight_audit.run_audit, ep_dir, is_short=False, video_path=final_mp4.name)
            if not ok_main and any("Visual Integrity" in r["check"] and r["status"] != "PASS" for r in rows_main):
                _update_job(stage="Auto-Repair: Re-rendering visuals")
                for ov in ("01_rough_cut_silent.mp4", "final_master.mp4", "FINAL_UPLOAD_READY.mp4"):
                    (ep_dir / ov).unlink(missing_ok=True)
                await build_episode.run_episode(ch, topic, target_m, debug_captions=False, ep_dir_override=ep_dir)
                final_mp4 = build_episode.mux_final_upload_ready(ep_dir, ep_dir / "FINAL_UPLOAD_READY.mp4")
                ok_main, rows_main = await asyncio.to_thread(preflight_audit.run_audit, ep_dir, is_short=False, video_path=final_mp4.name)

        dur_s = _ffprobe_duration(final_mp4)
        qa_summary = "; ".join(f"{r['check']}={r['status']}" for r in rows_main)
        review.update({
            "channel_key": ch,
            "job_id": job_id,
            "mode": mode,
            "final_mp4": str(final_mp4),
            "short_mp4": str(short_mp4) if short_mp4 else "",
            "runtime_sec": dur_s,
            "preflight_ok": ok_main,
            "qa_summary": qa_summary,
            "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })

        # Automatic Mode: schedule-upload only if Preflight PASSES + OAuth exists
        if mode == "auto":
            if not ok_main:
                _save_state(lambda d: (d.update({"pending_review": review, "active_job": None, "last_error": f"Auto stopped: Preflight FAIL ({qa_summary})"})))
                _tg_send(f"\u26A0\uFE0F AUTO PAUSED — Preflight FAILED for {ch.upper()}\n{qa_summary}\nOpen Dashboard -> Pick Title & Thumb to review.")
                return 0
            tok_path = ROOT / "youtube_auth" / f"token_youtube_{ch}.json"
            if not tok_path.exists():
                _save_state(lambda d: (d.update({"pending_review": review, "active_job": None})))
                _tg_send(
                    f"\u2705 AUTO RENDER DONE ({ch.upper()}) — {dur_s/60:.1f}m\n"
                    f"\u26A0\uFE0F Missing OAuth token ({tok_path.name}). Saved locally; open Dashboard to review or authorize upload."
                )
                return 0
            _update_job(stage="Uploading (Scheduled Buffer)", stage_idx=8)
            sel_thumb = Path(review["thumbs"][review["selected_thumb"]]) if review["thumbs"] else None
            up = await asyncio.to_thread(
                youtube_uploader.upload_episode,
                ch, final_mp4, review["selected_title"], ep_dir / "description.txt", None, sel_thumb
            )
            review["upload"] = up
            _save_state(lambda d: (d.update({"last_completed": review, "active_job": None, "pending_review": None})))
            ch_short = {"archival_demo": "arch", "noir_telemetry_demo": "noir"}.get(ch, ch[:3])
            _tg_send(
                f"\U0001F680 AUTO SCHEDULED — {ch.upper()}\n"
                f"Title: {review['selected_title']}\n"
                f"Runtime: {dur_s/60:.1f}m | Thumb: {review['selected_thumb']}\n"
                f"Scheduled: {up.get('scheduled_ist')}\n"
                f"URL: {up.get('youtube_url')}",
                reply_markup={"inline_keyboard": [
                    [{"text": "\u23F8 Hold / Keep Private", "callback_data": f"hold:{up['video_id']}:{ch_short}", "style": "danger"}],
                    [{"text": "\U0001F3E0 Studio Home", "callback_data": "home"}],
                ]},
            )
            return 0

        # Manual Mode: pause cleanly for Title + Thumbnail pick
        _save_state(lambda d: (d.update({"pending_review": review, "active_job": None})))
        _tg_send(
            f"\u2705 READY FOR REVIEW — {ch.upper()}\n"
            f"Topic: {topic}\n"
            f"Runtime: {dur_s/60:.1f}m | Preflight: {'PASS' if ok_main else 'FAIL'}\n"
            f"Tap below to pick Thumbnail A/B/C & Title.",
            reply_markup={"inline_keyboard": [
                [{"text": "\U0001F5BC Pick Title & Thumb", "callback_data": "rev", "style": "success"}],
                [{"text": "\U0001F3E0 Studio Home", "callback_data": "home"}],
            ]},
        )
        return 0
    except Exception as exc:
        tb = traceback.format_exc()
        (ROOT / "tg_worker_last_error.txt").write_text(tb, encoding="utf-8")
        err_short = f"{type(exc).__name__}: {str(exc)[:240]}"
        _save_state(lambda d: (d.update({
            "active_job": None,
            "last_failed": {**job, "error": err_short, "failed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
        })))
        _tg_send(
            f"\u274C RENDER FAILED — {ch.upper()}\n{err_short}\n"
            f"Saved progress kept intact. Use Resume in Dashboard once fixed.",
            reply_markup={"inline_keyboard": [
                [{"text": "\u25B6\uFE0F Resume", "callback_data": "resume", "style": "success"}, {"text": "\U0001F9F9 Free Disk", "callback_data": "clean"}],
                [{"text": "\U0001F3E0 Studio Home", "callback_data": "home"}],
            ]},
        )
        return 1
    finally:
        _set_wake(False)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: tg_worker.py <job_id>")
    raise SystemExit(asyncio.run(run_job(sys.argv[1])))