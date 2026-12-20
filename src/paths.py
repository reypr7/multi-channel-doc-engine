"""Centralized, environment-driven filesystem paths and config loaders."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# Root of the repository; override via PIPELINE_ROOT in .env or shell.
PIPELINE_ROOT: Path = Path(
    os.getenv("PIPELINE_ROOT", str(Path(__file__).resolve().parents[1]))
).resolve()

CONFIG_DIR: Path = PIPELINE_ROOT / "config"
SRC_DIR: Path = PIPELINE_ROOT / "src"
ASSETS_DIR: Path = PIPELINE_ROOT / "assets"
GEO_DIR: Path = Path(os.getenv("GEO_ASSETS_DIR", str(ASSETS_DIR / "geo")))

EPISODES_DIR: Path = Path(os.getenv("EPISODES_DIR", str(PIPELINE_ROOT / "episodes")))
EXPORT_DIR: Path = Path(os.getenv("EXPORT_DIR", str(PIPELINE_ROOT / "exports")))
OUTPUT_DIR: Path = Path(os.getenv("OUTPUT_DIR", str(PIPELINE_ROOT / "output")))
CHECKPOINTS_DIR: Path = Path(os.getenv("CHECKPOINTS_DIR", str(PIPELINE_ROOT / "checkpoints")))
MEDIA_CACHE_DIR: Path = Path(os.getenv("MEDIA_CACHE_DIR", str(PIPELINE_ROOT / "media_cache")))
THUMB_HISTORY_DIR: Path = Path(os.getenv("THUMB_HISTORY_DIR", str(PIPELINE_ROOT / "thumb_history")))
VAULT_DIR: Path = Path(os.getenv("VISUAL_VAULT_DIR", str(PIPELINE_ROOT / "visual_vault")))
SECRETS_DIR: Path = Path(os.getenv("SECRETS_DIR", str(PIPELINE_ROOT / "secrets")))
LOGS_DIR: Path = Path(os.getenv("LOGS_DIR", str(PIPELINE_ROOT / "logs")))

# Config resolution: prefer explicit env var, then git-ignored local override, then demo example.
def _pick_config(env_key: str, local_name: str, example_name: str) -> Path:
    explicit = os.getenv(env_key, "").strip()
    if explicit:
        return Path(explicit)
    local_path = CONFIG_DIR / local_name
    if local_path.exists():
        return local_path
    return CONFIG_DIR / example_name


def channels_config_path() -> Path:
    return _pick_config("CHANNELS_CONFIG", "local_channels.json", "demo_channels.example.json")


def lock_spec_path() -> Path:
    return _pick_config("LOCK_SPEC_CONFIG", "local_lock_spec.json", "demo_lock_spec.json")


def prompts_config_path() -> Path:
    return _pick_config("PROMPTS_CONFIG", "local_prompts.json", "demo_prompts.example.json")


def load_json_config(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return {} if default is None else default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_channels_config() -> dict[str, Any]:
    data = load_json_config(channels_config_path(), default={})
    return data if isinstance(data, dict) else {}


def load_lock_spec() -> dict[str, Any]:
    data = load_json_config(lock_spec_path(), default={})
    return data if isinstance(data, dict) else {}


def load_prompts_config() -> dict[str, Any]:
    data = load_json_config(prompts_config_path(), default={})
    return data if isinstance(data, dict) else {}


def get_env_path(env_key: str, default: Path) -> Path:
    raw = os.getenv(env_key, "").strip()
    return Path(raw) if raw else default
