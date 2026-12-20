"""
Multi-Channel YouTube OAuth Registry & Helper (youtube_auth.py)
---------------------------------------------------------------
Official Google OAuth 2.0 (`google-auth` / `google-auth-oauthlib`) only.
Reads channel -> Google account -> isolated token path mappings from
`secrets/channel_accounts.json` and uses `secrets/client_secret.json`.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import webbrowser
from pathlib import Path
from typing import Any

from src.paths import PIPELINE_ROOT, SECRETS_DIR

BASE_DIR = PIPELINE_ROOT
TOKENS_DIR = SECRETS_DIR / "tokens"
ACCOUNTS_FILE = Path(os.getenv("YOUTUBE_ACCOUNTS_PATH", str(SECRETS_DIR / "channel_accounts.json")))
CLIENT_SECRET_FILE = Path(os.getenv("YOUTUBE_CLIENT_SECRET_PATH", str(SECRETS_DIR / "client_secret.json")))

SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/yt-analytics-monetary.readonly",
]

BRAVE_CANDIDATES = [
    Path(r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
    Path(r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe"),
    Path.home() / r"AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe",
]


def _load_accounts() -> dict[str, dict[str, str]]:
    if not ACCOUNTS_FILE.exists():
        raise FileNotFoundError(
            f"Channel accounts registry not found: {ACCOUNTS_FILE}"
        )
    with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _resolve_token_path(raw_path: str) -> Path:
    p = Path(raw_path)
    return p if p.is_absolute() else (BASE_DIR / p)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _find_brave_exe() -> str | None:
    for cand in BRAVE_CANDIDATES:
        if cand.exists():
            return str(cand)
    return shutil.which("brave") or shutil.which("brave-browser")


def _register_brave_if_available() -> bool:
    brave_exe = _find_brave_exe()
    if not brave_exe:
        return False
    try:
        webbrowser.register("brave", None, webbrowser.BackgroundBrowser(brave_exe), preferred=True)
        return True
    except Exception:
        return False


def get_youtube_credentials(channel_key: str):
    """
    Load saved OAuth credentials for `channel_key` and silently refresh
    expired access tokens without opening a browser.
    """
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    accounts = _load_accounts()
    if channel_key not in accounts:
        raise KeyError(f"Unknown channel_key '{channel_key}'. Valid: {list(accounts.keys())}")

    token_path = _resolve_token_path(accounts[channel_key]["token_path"])
    if not token_path.exists():
        raise FileNotFoundError(
            f"No OAuth token found for '{channel_key}' at {token_path}. "
            f"Run: python youtube_auth.py --channel {channel_key}"
        )

    creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        _atomic_write_text(token_path, creds.to_json())

    if not creds.valid:
        raise RuntimeError(
            f"Credentials for '{channel_key}' are invalid and cannot be refreshed. "
            f"Re-run: python youtube_auth.py --channel {channel_key}"
        )
    return creds


def _verify_youtube_channel(creds) -> dict[str, str]:
    from googleapiclient.discovery import build

    yt = build("youtube", "v3", credentials=creds)
    resp = yt.channels().list(part="snippet", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        return {"id": "", "title": "(no YouTube channel found on this Google account)"}
    ch = items[0]
    return {
        "id": ch.get("id", ""),
        "title": (ch.get("snippet") or {}).get("title", ""),
    }


def authorize_channel(channel_key: str) -> dict[str, Any]:
    """Run InstalledAppFlow for `channel_key`, save token, and verify channel title/ID."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not CLIENT_SECRET_FILE.exists():
        raise FileNotFoundError(
            f"Missing {CLIENT_SECRET_FILE}. Download your Desktop App OAuth client JSON "
            f"from Google Cloud Console and save it as {CLIENT_SECRET_FILE}."
        )

    accounts = _load_accounts()
    if channel_key not in accounts:
        raise KeyError(f"Unknown channel_key '{channel_key}'. Valid: {list(accounts.keys())}")

    entry = accounts[channel_key]
    email = entry["email"]
    token_path = _resolve_token_path(entry["token_path"])

    print(f"\n=== Authorizing '{channel_key}' ===")
    print(f"IMPORTANT: In the browser, sign in / click Google account: {email}")
    brave_used = _register_brave_if_available()
    print(f"Browser: {'Brave' if brave_used else 'Default system browser'}")

    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET_FILE), SCOPES)
    creds = flow.run_local_server(
        port=0,
        access_type="offline",
        prompt="consent",
        login_hint=email,
    )

    info = _verify_youtube_channel(creds)
    print(f"Authorized YouTube Channel: '{info['title']}' (ID: {info['id']})")

    _atomic_write_text(token_path, creds.to_json())
    print(f"Saved token -> {token_path}")
    return {"channel_key": channel_key, "email": email, "youtube_channel": info, "token_path": str(token_path)}


def print_status() -> int:
    """Print token status for all configured channels without requiring client_secret.json."""
    TOKENS_DIR.mkdir(parents=True, exist_ok=True)
    accounts = _load_accounts()
    client_secret_ok = CLIENT_SECRET_FILE.exists()

    print(f"Client secret ({CLIENT_SECRET_FILE.name}): {'PRESENT' if client_secret_ok else 'MISSING (drop into secrets/client_secret.json)'}")
    print("-" * 78)

    for key, entry in accounts.items():
        email = entry.get("email", "")
        token_path = _resolve_token_path(entry["token_path"])
        if not token_path.exists():
            state = "NEEDS_AUTH (no token)"
        else:
            try:
                from google.oauth2.credentials import Credentials

                creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
                if creds.valid:
                    state = "VALID"
                elif creds.expired and creds.refresh_token:
                    state = "REFRESHABLE (expired access token, refresh_token present)"
                else:
                    state = "NEEDS_REAUTH (invalid/no refresh_token)"
            except Exception as exc:
                state = f"ERROR ({exc})"
        print(f"  {key:<20} | {email:<32} | {state}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Multi-Channel YouTube OAuth Helper")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true", help="Show OAuth token status for all channels")
    group.add_argument("--channel", type=str, help="Authorize a single channel key")
    group.add_argument("--all", action="store_true", help="Authorize all configured channels sequentially")

    args = parser.parse_args(argv)
    if args.status:
        return print_status()

    if args.channel:
        authorize_channel(args.channel)
        return 0

    if args.all:
        accounts = _load_accounts()
        for key in accounts:
            authorize_channel(key)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
