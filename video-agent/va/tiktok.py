"""TikTok official Content Posting API client (Login Kit for Desktop + PKCE).

Modes:
  draft  -> /v2/post/publish/inbox/video/init/  (scope video.upload): lands in the account's TikTok inbox/drafts;
            the owner finishes and posts it in the TikTok app. Works for unaudited apps.
  direct -> /v2/post/publish/video/init/        (scope video.publish): posts directly. Unaudited apps are limited
            to private (SELF_ONLY) posting until TikTok audits the app.
Every direct post sets is_aigc=true (TikTok's "AI-generated" label). Direct posts follow TikTok's content-sharing
UX rules: fresh creator_info per post, privacy chosen by the user with no default, interactions off by default and
locked when the creator disabled them, commercial-content disclosure, music-usage consent, max-duration check.
"""
from __future__ import annotations

import hashlib
import http.server
import secrets
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from pathlib import Path

import requests

from . import secure_store

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
REDIRECT_PORT = 3455
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/callback/"
SCOPES = "user.info.basic,video.upload,video.publish,video.list"  # video.list feeds best-time learning
CHUNK = 10 * 1024 * 1024  # 5-64 MB allowed; files under 5 MB go in one chunk


class TikTokError(RuntimeError):
    pass


@dataclass
class AppCredentials:
    client_key: str
    client_secret: str


def app_credentials() -> AppCredentials | None:
    raw = secure_store.get("tiktok_app")
    return AppCredentials(**raw) if raw else None


def set_app_credentials(client_key: str, client_secret: str) -> None:
    if not client_key.strip() or not client_secret.strip():
        raise TikTokError("client key and secret are both required")
    secure_store.put("tiktok_app", {"client_key": client_key.strip(), "client_secret": client_secret.strip()})


def accounts() -> dict[str, dict]:
    """label -> {open_id, display_name, access_token, refresh_token, expires_at, refresh_expires_at, scope}"""
    return secure_store.get("tiktok_accounts", {})


def account_labels() -> list[str]:
    return sorted(accounts())


def _save_account(label: str, token: dict, display_name: str = "") -> None:
    data = accounts()
    now = time.time()
    data[label] = {
        "open_id": token["open_id"], "display_name": display_name or label, "scope": token.get("scope", ""),
        "access_token": token["access_token"], "refresh_token": token["refresh_token"],
        "expires_at": now + int(token.get("expires_in", 0)) - 60,
        "refresh_expires_at": now + int(token.get("refresh_expires_in", 0)),
    }
    secure_store.put("tiktok_accounts", data)


def remove_account(label: str) -> None:
    data = accounts()
    data.pop(label, None)
    secure_store.put("tiktok_accounts", data)


# ---------------- OAuth (Login Kit for Desktop, PKCE with hex SHA256 challenge) ----------------

def _wait_for_code(state: str, timeout_s: int) -> str:
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            result.update(query)
            ok = "code" in query and query.get("state") == state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Account connected. You can close this tab." if ok else "Login failed or was cancelled."
            self.wfile.write(f"<h2>{msg}</h2>".encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", REDIRECT_PORT), Handler)
    server.timeout = 1
    deadline = time.time() + timeout_s
    while not result and time.time() < deadline:
        server.handle_request()
    server.server_close()
    if not result:
        raise TikTokError("login timed out")
    if result.get("state") != state:
        raise TikTokError("state mismatch (possible CSRF); try again")
    if "code" not in result:
        raise TikTokError(f"authorization failed: {result.get('error_description') or result.get('error')}")
    return result["code"]


def connect_account(label: str, timeout_s: int = 300) -> str:
    """Opens the TikTok login page in the default browser; the account OWNER signs in and approves."""
    app = app_credentials()
    if app is None:
        raise TikTokError("Set the TikTok developer app client key/secret first (Settings tab).")
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = hashlib.sha256(verifier.encode()).hexdigest()
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_key": app.client_key, "scope": SCOPES, "response_type": "code", "redirect_uri": REDIRECT_URI,
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })
    threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    code = _wait_for_code(state, timeout_s)
    token = _token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
                            "code_verifier": verifier})
    name = ""
    try:
        info = _api("GET", "/user/info/?fields=open_id,display_name", token["access_token"])
        name = info.get("user", {}).get("display_name", "")
    except TikTokError:
        pass
    _save_account(label, token, name)
    return name or label


def _token_request(fields: dict) -> dict:
    app = app_credentials()
    if app is None:
        raise TikTokError("TikTok app credentials not set")
    resp = requests.post(f"{API}/oauth/token/", data={"client_key": app.client_key,
                                                      "client_secret": app.client_secret, **fields},
                         headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30)
    body = resp.json()
    if resp.status_code != 200 or "access_token" not in body:
        raise TikTokError(f"token request failed: {body.get('error_description') or body.get('error') or resp.status_code}")
    return body


def _access_token(label: str) -> str:
    acct = accounts().get(label)
    if acct is None:
        raise TikTokError(f"unknown account {label}")
    if time.time() < acct["expires_at"]:
        return acct["access_token"]
    if time.time() > acct["refresh_expires_at"]:
        raise TikTokError(f"{label}: login expired, reconnect the account")
    token = _token_request({"grant_type": "refresh_token", "refresh_token": acct["refresh_token"]})
    _save_account(label, token, acct.get("display_name", ""))  # refresh tokens rotate: always persist the new one
    return token["access_token"]


def _api(method: str, path: str, token: str, json_body: dict | None = None) -> dict:
    resp = requests.request(method, API + path, json=json_body, timeout=60, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"})
    try:
        body = resp.json()
    except ValueError:
        raise TikTokError(f"{path}: HTTP {resp.status_code}") from None
    err = body.get("error") or {}
    if err.get("code") != "ok" and (err.get("code") is not None or resp.status_code >= 400):
        raise TikTokError(f"{path}: {err.get('code') or resp.status_code} - {err.get('message')}")
    return body.get("data", {})


# ---------------- posting ----------------

def creator_info(label: str) -> dict:
    return _api("POST", "/post/publish/creator_info/query/", _access_token(label))


def _source_info_from_size(size: int) -> dict:
    # total_chunk_count = floor(size / chunk); the remainder rides on the last chunk (TikTok media transfer guide).
    # Below CHUNK a split would give floor(size/CHUNK) == 0 chunks (invalid); one whole-file chunk is valid up to 64 MB.
    if size < CHUNK:
        chunk, count = size, 1
    else:
        chunk, count = CHUNK, max(1, size // CHUNK)
    return {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}


def _source_info(video: Path) -> dict:
    return _source_info_from_size(video.stat().st_size)


def chunk_plan(size: int) -> list[tuple[int, int]]:
    """Byte ranges the uploader sends; exposed for tests."""
    src = _source_info_from_size(size)
    chunk, count = src["chunk_size"], src["total_chunk_count"]
    return [(i * chunk, size - 1 if i == count - 1 else (i + 1) * chunk - 1) for i in range(count)]


def _upload(upload_url: str, video: Path, source: dict) -> None:
    size = source["video_size"]
    plan = chunk_plan(size)
    count = len(plan)
    with video.open("rb") as f:
        for i, (start, end) in enumerate(plan):
            f.seek(start)
            data = f.read(end - start + 1)
            resp = requests.put(upload_url, data=data, timeout=300, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(data)),
                "Content-Range": f"bytes {start}-{end}/{size}"})
            # 206 = more chunks expected, 201 = all received (media transfer guide); anything else means the upload broke.
            if resp.status_code != (201 if i == count - 1 else 206):
                raise TikTokError(f"upload chunk {i + 1}/{count} failed: HTTP {resp.status_code} {resp.text[:200]}")


def _utf16_truncate(text: str, limit: int) -> str:
    # TikTok counts title length in UTF-16 code units; emoji take two, so a code-point slice can overrun.
    out, used = [], 0
    for ch in text:
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > limit:
            break
        out.append(ch)
    return "".join(out)


PRIVACY_LABELS = {
    "PUBLIC_TO_EVERYONE": "Everyone",
    "MUTUAL_FOLLOW_FRIENDS": "Friends",
    "FOLLOWER_OF_CREATOR": "Followers",
    "SELF_ONLY": "Only me",
}
MUSIC_POLICY_URL = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en"
BRANDED_POLICY_URL = "https://www.tiktok.com/legal/page/global/bc-policy/en"


@dataclass
class PostSettings:
    """Choices the user makes on the post screen. Nothing here has a pre-filled value except 'off' (TikTok UX rules)."""
    privacy_level: str | None = None
    allow_comment: bool = False
    allow_duet: bool = False
    allow_stitch: bool = False
    commercial: bool = False      # "Disclose video content" toggle
    your_brand: bool = False      # promoting yourself/your business -> "Promotional content" label
    branded_content: bool = False  # paid partnership for a third party -> "Paid partnership" label

    @classmethod
    def from_dict(cls, data: dict | None) -> "PostSettings":
        data = data or {}
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def settings_problems(s: PostSettings, info: dict, duration_s: float | None = None) -> list[str]:
    """Every reason the post screen must not allow publishing. Empty list = OK to publish."""
    problems = []
    allowed = info.get("privacy_level_options", [])
    if not s.privacy_level:
        problems.append("choose who can view this video (privacy has no default)")
    elif s.privacy_level not in allowed:
        problems.append(f"privacy '{PRIVACY_LABELS.get(s.privacy_level, s.privacy_level)}' is not available for this "
                        f"account; options: {', '.join(PRIVACY_LABELS.get(p, p) for p in allowed)}")
    if s.commercial and not (s.your_brand or s.branded_content):
        problems.append("content disclosure is on: select 'Your brand' and/or 'Branded content', or turn it off")
    if s.commercial and s.branded_content and s.privacy_level == "SELF_ONLY":
        problems.append("branded content cannot be private: choose a different visibility")
    max_s = info.get("max_video_post_duration_sec")
    if duration_s and max_s and duration_s > max_s:
        problems.append(f"video is {duration_s:.0f}s; this account can post at most {max_s}s")
    return problems


def disclosure_label(s: PostSettings) -> str:
    if not s.commercial:
        return ""
    if s.branded_content:
        return "Your video will be labeled as 'Paid partnership'."
    if s.your_brand:
        return "Your video will be labeled as 'Promotional content'."
    return ""


def consent_markdown(s: PostSettings) -> str:
    # Exact declaration TikTok's content-sharing guidelines require next to the publish button.
    if s.commercial and s.branded_content:
        return (f"By posting, you agree to TikTok's [Branded Content Policy]({BRANDED_POLICY_URL}) and "
                f"[Music Usage Confirmation]({MUSIC_POLICY_URL}).")
    return f"By posting, you agree to TikTok's [Music Usage Confirmation]({MUSIC_POLICY_URL})."


def build_post_info(caption: str, s: PostSettings, info: dict) -> dict:
    """post_info for direct posting. Interactions the creator disabled in TikTok stay disabled whatever the UI says."""
    return {
        "title": _utf16_truncate(caption, 2200), "privacy_level": s.privacy_level, "is_aigc": True,
        "disable_comment": not s.allow_comment or bool(info.get("comment_disabled")),
        "disable_duet": not s.allow_duet or bool(info.get("duet_disabled")),
        "disable_stitch": not s.allow_stitch or bool(info.get("stitch_disabled")),
        "brand_organic_toggle": bool(s.commercial and s.your_brand),
        "brand_content_toggle": bool(s.commercial and s.branded_content),
        "video_cover_timestamp_ms": 100,  # the chosen cover is baked in as the first 0.3 s (thumbnail.apply_cover)
    }


def publish(label: str, video: Path, caption: str, mode: str = "draft", settings: PostSettings | dict | None = None,
            duration_s: float | None = None) -> str:
    """Returns publish_id. Caller is responsible for human approval + ledger checks (see ledger.py).

    Direct posts re-fetch creator_info right before init, so a queued post is re-validated at its slot against the
    account's current options (TikTok requires fresh creator_info for every post).
    """
    token = _access_token(label)
    source = _source_info(video)
    if mode == "draft":
        data = _api("POST", "/post/publish/inbox/video/init/", token, {"source_info": source})
    elif mode == "direct":
        s = settings if isinstance(settings, PostSettings) else PostSettings.from_dict(settings)
        info = creator_info(label)
        problems = settings_problems(s, info, duration_s)
        if problems:
            raise TikTokError("; ".join(problems))
        data = _api("POST", "/post/publish/video/init/", token,
                    {"post_info": build_post_info(caption, s, info), "source_info": source})
    else:
        raise TikTokError(f"unknown mode {mode}")
    _upload(data["upload_url"], video, source)
    return data["publish_id"]


def status(label: str, publish_id: str) -> dict:
    return _api("POST", "/post/publish/status/fetch/", _access_token(label), {"publish_id": publish_id})


FINAL_STATUSES = {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX", "FAILED"}


def wait_status(label: str, publish_id: str, timeout_s: float = 90, every_s: float = 5) -> dict:
    """Poll until TikTok finishes processing (or timeout); returns the last status body."""
    deadline = time.time() + timeout_s
    while True:
        body = status(label, publish_id)
        if body.get("status") in FINAL_STATUSES or time.time() >= deadline:
            return body
        time.sleep(every_s)


def describe_status(body: dict) -> str:
    st = body.get("status", "UNKNOWN")
    text = {"PROCESSING_UPLOAD": "uploading", "PROCESSING_DOWNLOAD": "TikTok is downloading the file",
            "SEND_TO_USER_INBOX": "in the account's TikTok inbox: open TikTok to finish and post it",
            "PUBLISH_COMPLETE": "published", "FAILED": f"FAILED ({body.get('fail_reason', 'no reason given')})"}.get(st, st)
    if st not in FINAL_STATUSES:
        text += " - still processing, it can take a few minutes to appear on the profile"
    return text

