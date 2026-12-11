"""DriveHub - one dashboard for all your Google accounts.

Runs locally on your PC. Tokens stay in ./tokens on this machine only.
"""
import json
import os
import re
import sys
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
DATA = Path(os.environ.get("DRIVEHUB_DATA", Path.home() / ".drivehub"))
TOKENS = DATA / "tokens"
CLIENT_SECRET = DATA / "client_secret.json"
TOKENS.mkdir(parents=True, exist_ok=True)

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/drive.readonly",
]

PORT = int(os.environ.get("DRIVEHUB_PORT", "8765"))
app = Flask(__name__, static_folder=str(BASE / "static"))
_auth_lock = threading.Lock()


# ---------- credentials ----------
def _token_path(email: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9@._-]", "_", email)
    return TOKENS / f"{safe}.json"


def _load_creds(path: Path) -> Credentials | None:
    try:
        creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    except Exception:
        return None
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            path.write_text(creds.to_json())
        except Exception:
            return None
    return creds if creds.valid else None


def _accounts() -> dict[str, Path]:
    return {p.stem: p for p in sorted(TOKENS.glob("*.json"))}


def _drive(email: str):
    path = _accounts().get(email) or _token_path(email)
    creds = _load_creds(path)
    if not creds:
        raise PermissionError(f"Sign-in expired for {email}. Remove and add it again.")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


# ---------- data ----------
def _quota(email: str) -> dict:
    try:
        about = _drive(email).about().get(fields="user,storageQuota").execute()
    except (PermissionError, HttpError) as e:
        return {"email": email, "error": str(e)}
    q = about.get("storageQuota", {})
    usage = int(q.get("usage", 0))
    drive = int(q.get("usageInDrive", 0))
    trash = int(q.get("usageInDriveTrash", 0))
    limit = int(q["limit"]) if "limit" in q else None  # missing = unlimited
    user = about.get("user", {})
    return {
        "email": email,
        "name": user.get("displayName", email),
        "photo": user.get("photoLink"),
        "limit": limit,
        "usage": usage,
        "drive": drive,
        "trash": trash,
        # Google exposes no separate Photos/Gmail numbers; this is everything not in Drive.
        "other": max(usage - drive, 0),
        "free": (limit - usage) if limit is not None else None,
    }


FILE_FIELDS = (
    "nextPageToken, files(id,name,mimeType,size,quotaBytesUsed,modifiedTime,"
    "webViewLink,iconLink,thumbnailLink,trashed,ownedByMe)"
)


def _files(email: str, q: str, order: str, page_size: int, page_token: str | None):
    resp = (
        _drive(email)
        .files()
        .list(
            q=q,
            orderBy=order,
            pageSize=page_size,
            pageToken=page_token or None,
            fields=FILE_FIELDS,
            spaces="drive",
        )
        .execute()
    )
    for f in resp.get("files", []):
        f["account"] = email
        f["bytes"] = int(f.get("quotaBytesUsed") or f.get("size") or 0)
    return resp


# Live sync: Drive push webhooks need a public HTTPS server, so poll the Changes feed instead.
_page_tokens: dict[str, str] = {}
_tokens_lock = threading.Lock()


def _has_changes(email: str) -> bool:
    """True if anything in this Drive changed since the last poll."""
    drive = _drive(email)
    with _tokens_lock:
        token = _page_tokens.get(email)
    if not token:
        token = drive.changes().getStartPageToken().execute()["startPageToken"]
        with _tokens_lock:
            _page_tokens[email] = token
        return False
    changed = False
    while token:
        resp = (
            drive.changes()
            .list(
                pageToken=token,
                pageSize=1000,
                spaces="drive",
                includeRemoved=True,
                fields="nextPageToken,newStartPageToken,changes(fileId)",
            )
            .execute()
        )
        changed = changed or bool(resp.get("changes"))
        if "newStartPageToken" in resp:
            with _tokens_lock:
                _page_tokens[email] = resp["newStartPageToken"]
            break
        token = resp.get("nextPageToken")
    return changed


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


# ---------- API ----------
@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/status")
def status():
    return jsonify({"configured": CLIENT_SECRET.exists(), "dataDir": str(DATA)})


@app.post("/api/client-secret")
def upload_client_secret():
    raw = request.get_data(as_text=True)
    try:
        data = json.loads(raw)
        assert "installed" in data, "Use an OAuth client of type 'Desktop app'."
    except Exception as e:
        return jsonify({"error": f"Invalid client_secret.json: {e}"}), 400
    CLIENT_SECRET.write_text(raw)
    return jsonify({"ok": True})


@app.get("/api/accounts")
def list_accounts():
    emails = list(_accounts())
    with ThreadPoolExecutor(max_workers=8) as ex:
        quotas = list(ex.map(_quota, emails))
    return jsonify(quotas)


@app.get("/api/poll")
def poll():
    """Cheap check across all accounts: which ones changed since last call."""
    emails = list(_accounts())

    def run(email):
        try:
            return email, _has_changes(email), None
        except Exception as e:
            return email, False, f"{email}: {e}"

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(run, emails))
    return jsonify(
        {
            "changed": [e for e, c, _ in results if c],
            "errors": [err for _, _, err in results if err],
        }
    )


@app.post("/api/accounts")
def add_account():
    if not CLIENT_SECRET.exists():
        return jsonify({"error": "Add client_secret.json first."}), 400
    if not _auth_lock.acquire(blocking=False):
        return jsonify({"error": "A sign-in is already in progress."}), 409
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
        creds = flow.run_local_server(
            port=0,
            prompt="consent select_account",
            access_type="offline",
            open_browser=True,
            success_message="Account connected. You can close this tab and return to DriveHub.",
            timeout_seconds=300,
        )
        info = build("oauth2", "v2", credentials=creds, cache_discovery=False).userinfo().get().execute()
        email = info["email"]
        _token_path(email).write_text(creds.to_json())
        return jsonify({"ok": True, "email": email})
    except Exception as e:
        return jsonify({"error": f"Sign-in failed: {e}"}), 500
    finally:
        _auth_lock.release()


@app.delete("/api/accounts/<email>")
def remove_account(email):
    path = _accounts().get(email)
    if path:
        creds = _load_creds(path)
        if creds:
            try:
                import requests

                requests.post(
                    "https://oauth2.googleapis.com/revoke",
                    params={"token": creds.token},
                    timeout=10,
                )
            except Exception:
                pass
        path.unlink(missing_ok=True)
    with _tokens_lock:
        _page_tokens.pop(email, None)
    return jsonify({"ok": True})


@app.get("/api/files")
def files():
    """Browse one account, or search all accounts.

    ?account=<email>|all  &q=<name search>  &view=largest|recent|trash  &type=<mime group>
    """
    account = request.args.get("account", "all")
    text = request.args.get("q", "").strip()
    view = request.args.get("view", "largest")
    mtype = request.args.get("type", "")
    page_token = request.args.get("pageToken")

    clauses = ["trashed = true" if view == "trash" else "trashed = false"]
    if view != "trash":
        clauses.append("'me' in owners")
    clauses.append("mimeType != 'application/vnd.google-apps.folder'")
    if text:
        clauses.append(f"name contains '{_esc(text)}'")
    groups = {
        "image": "mimeType contains 'image/'",
        "video": "mimeType contains 'video/'",
        "audio": "mimeType contains 'audio/'",
        "pdf": "mimeType = 'application/pdf'",
        "doc": "mimeType contains 'application/vnd.google-apps'",
        "archive": "(mimeType contains 'zip' or mimeType contains 'compressed' or mimeType contains 'x-rar')",
    }
    if mtype in groups:
        clauses.append(groups[mtype])
    q = " and ".join(clauses)
    order = "modifiedTime desc" if view == "recent" else "quotaBytesUsed desc"

    emails = list(_accounts()) if account == "all" else [account]
    per = 100 if len(emails) == 1 else 50

    def run(email):
        try:
            return _files(email, q, order, per, page_token if len(emails) == 1 else None)
        except Exception as e:
            return {"files": [], "error": f"{email}: {e}"}

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(run, emails))

    out = [f for r in results for f in r.get("files", [])]
    if view == "recent":
        out.sort(key=lambda f: f.get("modifiedTime", ""), reverse=True)
    else:
        out.sort(key=lambda f: f["bytes"], reverse=True)
    return jsonify(
        {
            "files": out,
            "errors": [r["error"] for r in results if "error" in r],
            "nextPageToken": results[0].get("nextPageToken") if len(emails) == 1 else None,
        }
    )


def main():
    url = f"http://127.0.0.1:{PORT}"
    server = threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=PORT, threaded=True, use_reloader=False),
        daemon=True,
    )
    server.start()
    try:
        import webview  # pywebview: native desktop window

        webview.create_window("DriveHub", url, width=1280, height=850, min_size=(900, 600))
        webview.start()
    except ImportError:
        webbrowser.open(url)
        print(f"DriveHub running at {url}  (Ctrl+C to quit)")
        server.join()


if __name__ == "__main__":
    main()
