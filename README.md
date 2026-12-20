# Multi-Channel Documentary Engine

A config-driven Python automation pipeline that turns a topic seed into a researched script, cloud-synthesized voiceover, frame-accurate code-motion visuals, dynamic maps, SFX bed, subtitles, and SEO/thumbnail packaging. Validated across 5 distinct visual grammars in production; this public repository ships **2 sanitized demo profiles** (`archival_demo` and `noir_telemetry_demo`) with zero private channels, credentials, or media assets.

---

## Pipeline Architecture

```text
+---------------+     +------------------+     +----------------------------+
| Topic / Queue | --> | Integrity Gate   | --> | [1/4] Research & Scripting |
| (CLI / Bot)   |     | (SHA-256 Vault)  |     | Live search + Gemini JSON  |
+---------------+     +------------------+     +----------------------------+
                                                             |
                                                             v
+-------------------------+     +----------------------------+
| Optional Upload /       | <-- | [4/4] Packaging & Dedupe   |
| Scheduling Hook         |     | Description, chapters,     |
| (SEMI_AUTO=1 default)   |     | SHA-256 + dHash thumb gate |
+-------------------------+     +----------------------------+
                                                             ^
                                                             |
+----------------------------+     +----------------------------+
| [2/4] Audio / Cloud TTS    | --> | [3/4] Visuals & Assembly   |
| Cumulative WAV timing lock |     | Variety guard, D3 maps,    |
| (<= 0.05s AV drift target) |     | Playwright image2pipe ->   |
| + SFX bed + SRT subtitles  |     | FFmpeg scene assembly      |
+----------------------------+     +----------------------------+
```

---

## How I Built It — Engineering Decisions & Real Bugs Solved

### 1. Config-Driven Multi-Channel Scaling
Each channel profile is defined declaratively in JSON (`config/demo_channels.example.json` + `config/demo_lock_spec.json` + `config/demo_prompts.example.json`) specifying palette, typography, TTS voice/chain, framing rules, map tier policy, and fallback media queries. Visual builders live in isolated modules under `src/render/templates/` (`archival_editorial.py` and `dark_telemetry.py` included here), so adding a new visual grammar requires only a config entry and one template module—without touching the orchestrator.

### 2. Audio-First Cumulative WAV Duration Lock (`<= 0.05s` Drift)
Early builds assigned per-scene rounded clip durations independently, causing small floating-point rounding errors to accumulate into noticeable audio/video desync across 10–15 minute episodes.
`lock_subbeat_durations_to_wavs()` in `src/guards/visual_variety_guard.py` tracks cumulative WAV seconds against cumulative integer video frames (`round(cum_wav_sec * fps) - cum_frames`), locking total AV drift to **<= 1 frame (`<= 0.05s`)** across 225-beat episodes.

### 3. Dynamic SVG / D3 / TopoJSON Maps & the Frozen `t=0` Keyframe Bug
A real bug appeared when fast Ken Burns keyframe capture rendered animated HTML/D3 map beats: taking a static screenshot at the start froze map routes, camera pans, and date stamps at `t = 0`.
To fix it, animated map and dossier templates expose a deterministic `window.renderAt(t, dur)` hook driven by `page.evaluate(...)` frame by frame (`f / float(fps)`) inside Playwright and piped directly into FFmpeg via `image2pipe`. Place names and years are extracted directly from the beat narration via a gazetteer/date resolver (`_cu_resolve_places`, `_cu_extract_date_label`) so maps always stay aligned with the voiceover.

### 4. Photo Framing Guard, `ImageEnhance.Brightness` Bug & Luminance Gate
- **No accidental full-bleed backgrounds:** Profiles with `allow_fullbleed_photo_bg: false` (configured in `demo_lock_spec.json` and enforced by `NO_FULLBLEED_OVERRIDES` in `src/guards/vault_runtime_renderer.py`) route sourced photography into framed plates/dossiers instead of washing out editorial backgrounds.
- **Brightness multiplier fix:** Passing `darken=0.06` directly into `PIL.ImageEnhance.Brightness.enhance()` produced nearly black frames (6% brightness instead of "darken by 6%"). Fixing the call to `darken=0.94` restored intended exposure.
- **Minimum luminance gate:** Before accepting a downloaded photo, `ImageStat.Stat(im.convert("L")).mean[0]` rejects near-black or corrupt assets below `28.0 / 255.0`.

### 5. Anti-Loop Pacing Planner & Dual-Layer Deduplication
- **Pacing planner (`src/guards/visual_variety_guard.py`):** Classifies each beat's intent (`geo`, `data`, `doc`, `person`, `scene`) and enforces exact caps and minimum beat gaps across graphs, documents, heroes, and maps (`max_graph_uses`, `graph_min_gap`, `doc_max_uses`, `map_cap`, zero consecutive template or frame duplicates).
- **Thumbnail & media deduplication (`src/guards/thumb_dedupe_guard.py` + `src/guards/vault_runtime_renderer.py`):** Blocks exact **SHA-256** matches, perceptual **64-bit `dHash`** near-duplicates (Hamming distance `<= 8`), and consecutive identical layout archetypes across the last 10 thumbnails per channel.

### 6. Integrity-Locked Template Vault
`src/guards/verify_visual_vault.py` hashes every template file into a `manifest.sha256` and raises `VISUAL_VAULT_TAMPERED` before an episode build starts if any locked file is modified, missing, or added. In production on Windows, the vault directory is paired with Read-Only NTFS ACL separation so automated scripts and subagents cannot accidentally overwrite approved templates.

### 7. Resilient LLM Orchestration & Checkpointed Studio Worker
- **Model/key rotation & strict JSON validation (`src/llm/gemini_resilient_engine.py`):** Rotates through configured API keys and a fallback Gemini model chain, discards truncated outputs (`MAX_TOKENS` / `SAFETY`), validates strict JSON blocks, and restarts failed stages atomically from full context.
- **Checkpointed worker (`src/orchestrator/checkpoint_manager.py`, `src/bot/telegram_studio.py`, `src/bot/tg_worker.py`):** Runs stage checkpoints so builds can resume from `[3/4]` visual rendering without regenerating completed TTS voiceovers, while tracking per-stage state under a single-instance socket lock.

---

## Tech Stack

Derived directly from AST import scanning across `src/` (see `requirements.txt`):

- **Runtime:** Python 3.11+ (tested on 3.12), FFmpeg & FFprobe (CLI)
- **Visual rendering & media:** Playwright (headless Chromium), Pillow (`PIL`), NumPy, SoundFile, optional `rembg`
- **LLM & cloud APIs:** `google-genai`, `gradio-client` (cloud TTS Space), `huggingface-hub`
- **Optional publishing hook:** `google-api-python-client`, `google-auth`, `google-auth-oauthlib`
- **Geo visualization assets (local, git-ignored):** D3 (`d3-array`, `d3-geo`), `topojson-client`, Natural Earth `world-atlas` TopoJSON (see `assets/geo/README.md`)

---

## Repository Structure

```text
multi-channel-doc-engine/
├── .env.example
├── .gitignore
├── LICENSE
├── README.md
├── requirements.txt
├── assets/
│   └── geo/README.md               # How to fetch open-license TopoJSON/D3 locally
├── config/
│   ├── demo_channels.example.json  # 2 sanitized demo profiles
│   ├── demo_lock_spec.json         # Variety caps, map policy, AV drift & dedupe limits
│   └── demo_prompts.example.json   # Placeholder prompt strings & storyboard JSON schema
├── scripts/
│   └── self_test.py                # Offline unit/mock self-test (no API calls)
└── src/
    ├── paths.py                    # Centralized PIPELINE_ROOT & config resolver
    ├── orchestrator/               # build_episode, checkpoint_manager, cleanup_manager, cadence_guard
    ├── llm/                        # gemini_resilient_engine, gemini_research, find_topics, vision_media_gate
    ├── audio/                      # audio_engine (cloud TTS + SFX bed + SRT timing)
    ├── render/                     # doc_engine_v2, fast_clip_renderer, browser_capture, hyperframes_hero, media_fetcher
    │   └── templates/              # archival_editorial.py, dark_telemetry.py
    ├── guards/                     # verify_visual_vault, visual_variety_guard, vault_runtime_renderer, thumb_dedupe_guard
    ├── packaging/                  # packaging_engine, thumbnail_engine, youtube_auth, youtube_uploader
    └── bot/                        # telegram_studio, tg_worker
```

---

## Local Setup & Commands

1. **Create a virtual environment & install Python dependencies:**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\Activate.ps1
   # macOS / Linux:
   source .venv/bin/activate

   pip install -r requirements.txt
   playwright install chromium
   ```
2. **Install system tools:** Ensure `ffmpeg` and `ffprobe` are available on your `PATH`.
3. **Configure environment variables:**
   ```bash
   cp .env.example .env
   ```
   Fill in only the API keys you need (keep `SEMI_AUTO=1` and `SKIP_DIRECT_TG=1` unless you explicitly enable optional upload/bot hooks).
4. **Optional geo map assets:** Follow `assets/geo/README.md` to download Natural Earth TopoJSON and D3 bundles into `assets/geo/`.
5. **Run the offline self-test suite (no API keys required):**
   ```bash
   python scripts/self_test.py
   ```
   This verifies `thumb_dedupe_guard`, `verify_visual_vault` (including tamper detection), `visual_variety_guard` (225-beat AV drift `< 0.05s` and anti-loop caps), and `cadence_guard` (72h gap and 2/week rolling cap).
6. **Check publishing cadence rules:**
   ```bash
   python -m src.orchestrator.cadence_guard --self-test
   ```
7. **Syntax verification across all modules:**
   ```bash
   python -m compileall -q src scripts
   ```

---

## Public Sanitization Notes

- Production channel names, handles, private niche configs, proprietary prompt copy, and OAuth tokens are excluded. Only 2 sanitized demo profiles (`archival_demo` and `noir_telemetry_demo`) are committed.
- No generated videos, audio files, thumbnails, images, or private integrity manifests are included in this repository.
- All filesystem paths resolve relative to `PIPELINE_ROOT` (via `src/paths.py`), and all credentials resolve from environment variables matching `.env.example`.
- A few legacy optional imports inside full-pipeline orchestration paths (e.g., extra channel builders, shorts/CapCut helpers, and local audio fallbacks) are intentionally omitted from this trimmed portfolio export and guarded or documented above.

---

## Roadmap

- Wire `src/guards/thumb_dedupe_guard.py` directly into the automated upload packaging gate before any scheduled publish.
- Add a `--dry-run` CLI mode in `src/orchestrator/build_episode.py` using mocked storyboard/audio fixtures for end-to-end local testing without cloud API calls.
- Add GitHub Actions CI for `py_compile`, `scripts/self_test.py`, and secret/leak scanning on every pull request.
- Finish migrating the remaining template dispatch branches inside `src/render/doc_engine_v2.py` to a pure dynamic plugin registry driven solely by `config/demo_channels.example.json`.
