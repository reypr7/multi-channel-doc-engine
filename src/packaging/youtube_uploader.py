"""Optional YouTube Data API v3 upload & scheduling hook (disabled under SEMI_AUTO=1)."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import webbrowser
from pathlib import Path

from src.paths import PIPELINE_ROOT, SECRETS_DIR, load_channels_config

AUTH_DIR = SECRETS_DIR
CLIENT_SECRET = Path(os.getenv("YOUTUBE_CLIENT_SECRET_PATH", str(AUTH_DIR / "client_secret.json")))
SCHED_FILE = PIPELINE_ROOT / "schedule_state.json"

SCOPE_MAP = {
    "youtube": ["https://www.googleapis.com/auth/youtube.upload"],
    "drive": ["https://www.googleapis.com/auth/drive.file"],
}


def _token_path_for(channel_key: str, kind: str) -> Path:
    channels = load_channels_config()
    cfg = channels.get(channel_key, {})
    env_name = str(cfg.get("token_env") or f"YOUTUBE_TOKEN_{channel_key.upper()}").strip()
    explicit = os.getenv(env_name, "").strip()
    if explicit and kind == "youtube":
        return Path(explicit)
    return AUTH_DIR / f"token_{kind}_{channel_key}.json"


def get_credentials(channel_key: str, kind: str = "youtube", interactive: bool = False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    AUTH_DIR.mkdir(parents=True, exist_ok=True)
    tok_path = _token_path_for(channel_key, kind)
    scopes = SCOPE_MAP[kind]
    creds = None
    if tok_path.exists():
        creds = Credentials.from_authorized_user_file(str(tok_path))
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            tok_path.write_text(creds.to_json(), encoding="utf-8")
        except Exception:
            creds = None
    if not creds or not creds.valid:
        if not interactive:
            raise FileNotFoundError(
                f"Missing {kind} OAuth token for '{channel_key}'. "
                f"Run: python -m src.packaging.youtube_uploader --auth {channel_key}"
            )
        if not CLIENT_SECRET.exists():
            raise FileNotFoundError(
                f"Place Google OAuth Desktop JSON at {CLIENT_SECRET} (or set YOUTUBE_CLIENT_SECRET_PATH)."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), scopes)
        creds = flow.run_local_server(port=0)
        tok_path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def next_publish_slot(channel_key: str) -> datetime.datetime:
    state: dict[str, str] = {}
    if SCHED_FILE.exists():
        try:
            state = json.loads(SCHED_FILE.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    base_today = now_utc.replace(hour=15, minute=0, second=0, microsecond=0)
    if base_today <= now_utc + datetime.timedelta(hours=2):
        base_today += datetime.timedelta(days=1)

    last_iso = state.get(channel_key)
    if last_iso:
        try:
            last_dt = datetime.datetime.fromisoformat(last_iso)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=datetime.timezone.utc)
            candidate = last_dt + datetime.timedelta(days=3)
            slot = candidate if candidate > now_utc + datetime.timedelta(hours=2) else base_today
        except Exception:
            slot = base_today
    else:
        slot = base_today

    state[channel_key] = slot.isoformat()
    SCHED_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return slot


def upload_pdf_to_drive(channel_key: str, pdf_path: Path) -> str:
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    creds = get_credentials(channel_key, kind="drive", interactive=False)
    drive = build("drive", "v3", credentials=creds)
    meta = {"name": pdf_path.name, "mimeType": "application/pdf"}
    media = MediaFileUpload(str(pdf_path), mimetype="application/pdf", resumable=True)
    f = drive.files().create(body=meta, media_body=media, fields="id,webViewLink").execute()
    fid = f["id"]
    drive.permissions().create(fileId=fid, body={"type": "anyone", "role": "reader"}).execute()
    return f.get("webViewLink") or f"https://drive.google.com/file/d/{fid}/view?usp=sharing"


def parse_description_and_tags(desc_file: Path, pdf_link: str) -> tuple[str, list[str]]:
    raw = desc_file.read_text(encoding="utf-8") if desc_file.exists() else ""
    if pdf_link:
        raw = raw.replace("[PASTE_PDF_LINK_HERE]", pdf_link)
    else:
        raw = re.sub(r"FREE WORKFLOW.*?\n.*?\[PASTE_PDF_LINK_HERE\]\s*", "", raw, flags=re.S)

    desc_body = raw
    tags: list[str] = []
    m_desc = re.search(r"DESCRIPTION:\s*([\s\S]*?)(?:\nTAGS:|$)", raw)
    if m_desc:
        desc_body = m_desc.group(1).strip()
    m_tags = re.search(r"TAGS:\s*(.+)$", raw, flags=re.MULTILINE)
    if m_tags:
        tags = [t.strip() for t in m_tags.group(1).split(",") if t.strip()][:25]
    return desc_body[:4900], tags


def upload_episode(
    channel_key: str,
    video_path: Path,
    chosen_title: str,
    desc_file: Path,
    pdf_path: Path | None = None,
    thumb_path: Path | None = None,
) -> dict:
    if os.getenv("SEMI_AUTO", "1") == "1":
        raise RuntimeError("Upload blocked because SEMI_AUTO=1. Set SEMI_AUTO=0 to enable publishing.")

    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    yt_creds = get_credentials(channel_key, kind="youtube", interactive=False)
    channels = load_channels_config()
    category_id = str(channels.get(channel_key, {}).get("category_id", "27"))

    pdf_link = ""
    if pdf_path and pdf_path.exists():
        try:
            pdf_link = upload_pdf_to_drive(channel_key, pdf_path)
        except Exception as exc:
            print(f"[DRIVE PDF WARN] {exc}", flush=True)

    description, tags = parse_description_and_tags(desc_file, pdf_link)
    pub_utc = next_publish_slot(channel_key)
    pub_iso = pub_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    youtube = build("youtube", "v3", credentials=yt_creds)
    body = {
        "snippet": {
            "title": chosen_title[:98],
            "description": description,
            "tags": tags,
            "categoryId": category_id,
            "defaultLanguage": "en",
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": pub_iso,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()

    vid_id = resp["id"]
    thumb_set = False
    if thumb_path and thumb_path.exists():
        try:
            youtube.thumbnails().set(
                videoId=vid_id,
                media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg"),
            ).execute()
            thumb_set = True
        except Exception as exc:
            print(f"[THUMBNAIL UPLOAD NOTE] {exc}", flush=True)

    return {
        "video_id": vid_id,
        "youtube_url": f"https://youtu.be/{vid_id}",
        "scheduled_utc": pub_iso,
        "pdf_url": pdf_link,
        "thumb_set": thumb_set,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Optional YouTube OAuth helper")
    ap.add_argument("--auth", help="Channel key from config to authorize via browser OAuth")
    args = ap.parse_args()
    if args.auth:
        print(f"--- Step 1/2: Authorizing YouTube Upload for {args.auth} ---")
        get_credentials(args.auth, kind="youtube", interactive=True)
        print(f"--- Step 2/2: Authorizing Google Drive PDF Upload for {args.auth} ---")
        get_credentials(args.auth, kind="drive", interactive=True)
        print(f"[AUTHORIZED] Saved OAuth tokens for {args.auth}")
