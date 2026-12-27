import json
import logging
import os
import time
from functools import wraps

from dotenv import load_dotenv

load_dotenv()

from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from groq import Groq
from werkzeug.middleware.proxy_fix import ProxyFix

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mailpilot")

app = Flask(__name__)
# Render/Railway terminate TLS at their proxy; trust X-Forwarded-* so request.url is https.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# --- Configuration (all via environment variables) -------------------------
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
CATEGORIES = ["LinkedIn", "IEEE", "ChatGPT", "Jobs", "Promotions", "Spam", "Newsletter", "Other"]

# llama-3.3-70b-versatile was retired by Groq on 2026-08-16; override via GROQ_MODEL if this changes again.
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
MAX_EMAILS = int(os.getenv("MAX_EMAILS", "15"))
# Pause between LLM calls to respect Groq's free-tier rate limit.
LLM_DELAY_SECONDS = float(os.getenv("LLM_DELAY_SECONDS", "2.5"))

# Signed-cookie sessions: SECRET_KEY must be stable across restarts/workers in production.
app.secret_key = os.getenv("SECRET_KEY") or os.urandom(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "0") == "1",
)

# OAuth over plain http is only acceptable for local development.
if os.getenv("OAUTHLIB_INSECURE_TRANSPORT") == "1":
    log.warning("OAUTHLIB_INSECURE_TRANSPORT enabled: use only for local development")

_groq_client = None


def get_groq_client():
    """Create the Groq client lazily so the app (and tests) can import without a key."""
    global _groq_client
    if _groq_client is None:
        _groq_client = Groq(api_key=os.getenv("GROQ_API_KEY"))
    return _groq_client


def ai_call(prompt, max_tokens=200):
    kwargs = {}
    if GROQ_MODEL.startswith("openai/gpt-oss"):
        # gpt-oss models spend part of max_tokens on hidden reasoning. Keep reasoning minimal
        # and leave headroom, otherwise short answers (e.g. a category name) come back empty.
        kwargs["extra_body"] = {"reasoning_effort": "low"}
        max_tokens += 300
    response = get_groq_client().chat.completions.create(
        model=GROQ_MODEL,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=max_tokens,
        **kwargs,
    )
    return (response.choices[0].message.content or "").strip()


# --- OAuth (web server flow, per-user session) -------------------------------
def build_flow(state=None):
    client_config = {
        "web": {
            "client_id": os.getenv("GOOGLE_CLIENT_ID"),
            "client_secret": os.getenv("GOOGLE_CLIENT_SECRET"),
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }
    redirect_uri = os.getenv("OAUTH_REDIRECT_URI") or url_for("oauth_callback", _external=True)
    return Flow.from_client_config(client_config, scopes=SCOPES, state=state, redirect_uri=redirect_uri)


def get_gmail_service():
    """Return a Gmail client for the logged-in user, or None if not authenticated."""
    data = session.get("creds")
    if not data:
        return None
    try:
        creds = Credentials.from_authorized_user_info(json.loads(data), SCOPES)
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                session["creds"] = creds.to_json()
            else:
                session.pop("creds", None)
                return None
    except (RefreshError, ValueError):
        # Token revoked or expired (Google testing-mode tokens last 7 days).
        session.pop("creds", None)
        return None
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def gmail_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        service = get_gmail_service()
        if service is None:
            return jsonify(error="auth_required"), 401
        return view(service, *args, **kwargs)

    return wrapper


def message_fields(service, msg_id):
    m = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
    headers = m["payload"]["headers"]
    subject = next((h["value"] for h in headers if h["name"] == "Subject"), "No Subject")
    sender = next((h["value"] for h in headers if h["name"] == "From"), "Unknown")
    return subject, sender, m.get("snippet", "")


# --- Routes ------------------------------------------------------------------
@app.route("/healthz")
def healthz():
    return jsonify(status="ok")


@app.route("/")
def index():
    if get_gmail_service() is None:
        return render_template("login.html")
    return render_template("index.html")


@app.route("/login")
def login():
    flow = build_flow()
    auth_url, state = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    session["oauth_state"] = state
    session["code_verifier"] = flow.code_verifier
    return redirect(auth_url)


@app.route("/oauth2callback")
def oauth_callback():
    expected_state = session.get("oauth_state")
    if request.args.get("error") or not expected_state or request.args.get("state") != expected_state:
        return redirect(url_for("index"))
    flow = build_flow(state=expected_state)
    flow.code_verifier = session.get("code_verifier")
    flow.fetch_token(authorization_response=request.url)
    session.pop("oauth_state", None)
    session.pop("code_verifier", None)
    session["creds"] = flow.credentials.to_json()
    return redirect(url_for("index"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/api/emails")
@gmail_required
def get_emails(service):
    results = service.users().messages().list(
        userId="me", labelIds=["INBOX"], q="is:unread", maxResults=MAX_EMAILS
    ).execute()

    emails = []
    for i, msg in enumerate(results.get("messages", [])):
        subject, sender, snippet = message_fields(service, msg["id"])
        category = ai_call(
            f"""Categorize this email into exactly one of: {', '.join(CATEGORIES)}
From: {sender}
Subject: {subject}
Preview: {snippet}
Reply with ONLY the category name.""",
            max_tokens=10,
        )
        category = next((c for c in CATEGORIES if c.lower() == category.strip(" .\n\"'").lower()), "Other")
        emails.append({"id": msg["id"], "subject": subject, "sender": sender,
                       "snippet": snippet, "category": category})
        if LLM_DELAY_SECONDS:
            time.sleep(LLM_DELAY_SECONDS)
    return jsonify(emails)


@app.route("/api/summary/<msg_id>")
@gmail_required
def get_summary(service, msg_id):
    subject, sender, snippet = message_fields(service, msg_id)
    summary = ai_call(f"""Summarize this email in 2-3 sentences clearly:
From: {sender}
Subject: {subject}
Content: {snippet}""")
    return jsonify({"summary": summary})


@app.route("/api/reply/<msg_id>")
@gmail_required
def draft_reply(service, msg_id):
    subject, sender, snippet = message_fields(service, msg_id)
    reply = ai_call(f"""Draft a short professional reply to this email:
From: {sender}
Subject: {subject}
Content: {snippet}

Write only the reply body, no subject line.""", max_tokens=300)
    return jsonify({"reply": reply})


@app.route("/api/delete/<msg_id>", methods=["DELETE"])
@gmail_required
def delete_email(service, msg_id):
    service.users().messages().trash(userId="me", id=msg_id).execute()
    return jsonify({"status": "deleted"})


@app.route("/api/archive/<msg_id>", methods=["POST"])
@gmail_required
def archive_email(service, msg_id):
    service.users().messages().modify(userId="me", id=msg_id, body={"removeLabelIds": ["INBOX"]}).execute()
    return jsonify({"status": "archived"})


@app.route("/api/label/<msg_id>", methods=["POST"])
@gmail_required
def apply_label(service, msg_id):
    category = (request.get_json(silent=True) or {}).get("category")
    if category not in CATEGORIES:
        return jsonify(error="invalid category"), 400
    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    label_id = next((l["id"] for l in labels if l["name"] == f"AI/{category}"), None)
    if not label_id:
        label_id = service.users().labels().create(userId="me", body={"name": f"AI/{category}"}).execute()["id"]
    service.users().messages().modify(userId="me", id=msg_id, body={"addLabelIds": [label_id]}).execute()
    return jsonify({"status": "labelled"})


if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG") == "1")
