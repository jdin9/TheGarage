"""Sign-in for The Garage, shared with The Mudroom.

People sign in once, on The Mudroom (mudroom.4pottery.ca). To sign someone
in here, The Garage sends them to The Mudroom's /auth/handoff with a random
state it keeps in its own cookie. The Mudroom sends them back with a one-time
code, and this server swaps code + state for who they are (Supabase function
`redeem_login_handoff`, called with the secret key). The Garage then keeps its
own sign-in cookie. Nothing is shared with the Shopify store on 4pottery.ca.

Settings (environment variables):
  SUPABASE_URL         The Mudroom's Supabase project URL.
  SUPABASE_SECRET_KEY  Its secret key (server only, never in the browser).
  SECRET_KEY           Signs The Garage's cookie. Any long random text.
  MUDROOM_URL          Default https://mudroom.4pottery.ca
  GARAGE_OPEN_TO       "admins" (default, while testing) or "everyone".

Without SUPABASE_URL (running on your own computer) there is no sign-in,
unless it's on Railway, where it refuses to run open.
"""

import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from html import escape

from flask import Blueprint, jsonify, redirect, request, session

# Just the project's address (https://xxxx.supabase.co); an API path pasted on the end is ignored.
SUPABASE_URL = re.sub(r"/(rest|auth)/v1$", "", os.environ.get("SUPABASE_URL", "").strip().rstrip("/"))
SECRET = os.environ.get("SUPABASE_SECRET_KEY", "")
MUDROOM_URL = os.environ.get("MUDROOM_URL", "https://mudroom.4pottery.ca").rstrip("/")
OPEN_TO = os.environ.get("GARAGE_OPEN_TO", "admins")
ON_SERVER = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_PROJECT_ID"))
ENABLED = bool(SUPABASE_URL)

# Pages anyone may load: sign-in itself and what the "coming soon" page uses.
PUBLIC = {"/style.css", "/logo.png", "/favicon.png", "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png"}
RECHECK_SECONDS = 600

bp = Blueprint("auth", __name__)
log = logging.getLogger("garage.auth")


def setup(app):
    """Turn on sign-in for the app (call once, after creating it)."""
    if ENABLED:
        if not SECRET or not os.environ.get("SECRET_KEY"):
            raise RuntimeError("Set SUPABASE_SECRET_KEY and SECRET_KEY to turn on sign-in.")
        app.secret_key = os.environ["SECRET_KEY"]
        app.config.update(
            SESSION_COOKIE_NAME="garage_session",
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE="Lax",
            SESSION_COOKIE_SECURE=not _local(),
            PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        )
    app.register_blueprint(bp)
    app.before_request(_gate)


def _local():
    return os.environ.get("GARAGE_LOCAL") == "1"


def _supabase(path, body=None):
    """Calls Supabase's API with the secret key. Returns parsed JSON, or None."""
    headers = {"apikey": SECRET, "Content-Type": "application/json", "Accept": "application/json"}
    if SECRET.startswith("eyJ"):
        # An older service_role key (a JWT) also goes in Authorization. The newer
        # sb_secret_ keys go in apikey only.
        headers["Authorization"] = f"Bearer {SECRET}"
    req = urllib.request.Request(
        f"{SUPABASE_URL}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method="POST" if body is not None else "GET",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.loads(res.read() or b"null")
    except urllib.error.HTTPError as e:
        log.error("Supabase %s %s: %s", path.split("?")[0], e.code, e.read()[:300].decode(errors="replace"))
        return None
    except (urllib.error.URLError, ValueError, TimeoutError) as e:
        log.error("Supabase %s: %s", path.split("?")[0], e)
        return None


def _who(user_id):
    """The person's username and whether they're an admin, or None if they're gone."""
    uid = urllib.parse.quote(user_id)
    rows = _supabase(f"/rest/v1/profiles?id=eq.{uid}&select=id,username,display_name")
    if not rows:
        return None
    admin = _supabase(f"/rest/v1/admins?user_id=eq.{uid}&select=user_id")
    return {
        "id": rows[0]["id"],
        "username": rows[0].get("username") or "",
        "name": rows[0].get("display_name") or "",
        "admin": bool(admin),
        "checked": int(time.time()),
    }


def current_user():
    """The signed-in person (a dict), or None. Rechecked against The Mudroom now and then."""
    if not ENABLED:
        return {"id": "local", "username": "local", "name": "", "admin": True, "checked": 0}
    user = session.get("user")
    if not user:
        return None
    if time.time() - user.get("checked", 0) > RECHECK_SECONDS:
        fresh = _who(user["id"])
        if fresh is None:
            session.clear()
            return None
        session["user"] = user = fresh
    return user


def _allowed(user):
    return OPEN_TO == "everyone" or user.get("admin")


def _gate():
    if not ENABLED:
        if ON_SERVER:
            return _page("Not set up yet", "The Garage isn't connected to The Mudroom yet."), 503
        return None
    path = request.path
    if path.startswith("/auth/") or path in PUBLIC:
        return None
    user = current_user()
    if user is None:
        if path.startswith("/api/"):
            return jsonify(error="Please sign in again (reload the page)."), 401
        nxt = request.full_path if request.query_string else path
        return redirect("/auth/start?next=" + urllib.parse.quote(nxt, safe=""))
    if not _allowed(user):
        if path.startswith("/api/"):
            return jsonify(error="The Garage isn't open yet."), 403
        return _page(
            "Coming soon",
            "The Garage is where you'll design your own texture rollers, plate presses, cookie cutters and stamps. "
            "It isn't open yet. We'll let you know on The Mudroom when it is.",
            link=(MUDROOM_URL, "Back to The Mudroom"),
        ), 403
    return None


def _safe_next(value):
    value = value or "/"
    if not value.startswith("/") or value.startswith("//") or value.startswith("/\\"):
        return "/"
    return value


@bp.get("/auth/start")
def start():
    state = secrets.token_urlsafe(32)
    session["handoff_state"] = state
    query = urllib.parse.urlencode({"app": "garage", "state": state, "next": _safe_next(request.args.get("next"))})
    return redirect(f"{MUDROOM_URL}/auth/handoff?{query}")


@bp.get("/auth/callback")
def callback():
    state = session.pop("handoff_state", None)
    code = request.args.get("code", "")
    nxt = _safe_next(request.args.get("next"))
    if not state:
        log.warning("Sign-in: no state cookie (cookie blocked, or SECRET_KEY changed)")
        return redirect("/auth/failed?why=cookie")
    user_id = _supabase("/rest/v1/rpc/redeem_login_handoff", {"p_app": "garage", "p_code": code, "p_state": state})
    if not isinstance(user_id, str):
        log.warning("Sign-in: code not accepted (%r)", user_id)
        return redirect("/auth/failed?why=code")
    user = _who(user_id)
    if not user:
        log.warning("Sign-in: no profile for %s", user_id)
        return redirect("/auth/failed?why=profile")
    session.clear()
    session.permanent = True
    session["user"] = user
    return redirect(nxt)


REASONS = {
    "cookie": "cookie",
    "code": "code not accepted",
    "profile": "account not found",
    "handoff": "The Mudroom couldn't make a sign-in code",
}


@bp.get("/auth/failed")
def failed():
    why = REASONS.get(request.args.get("why", ""), "")
    text = "We couldn't sign you in. It sometimes happens if the page sat open for a while."
    if why:
        text += f" (Reason: {why}.)"
    return _page("That didn't work", text, link=("/auth/start", "Try again")), 400


@bp.get("/auth/me")
def me():
    user = current_user()
    if not user:
        return jsonify(user=None)
    return jsonify(user={"username": user["username"], "name": user["name"], "admin": user["admin"]}, mudroom=MUDROOM_URL)


@bp.post("/auth/sign-out")
def sign_out():
    session.clear()
    return redirect(MUDROOM_URL)


def _page(title, text, link=None):
    button = f'<p><a class="button" href="{escape(link[0])}">{escape(link[1])}</a></p>' if link else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · The Garage</title><link rel="icon" href="/favicon.png" type="image/png">
<link rel="stylesheet" href="/style.css"></head>
<body><main class="page" style="max-width:36rem;margin:4rem auto;padding:0 1.25rem">
<img src="/logo.png" alt="4 Pottery" style="height:48px">
<h1>{escape(title)}</h1><p>{escape(text)}</p>{button}</main></body></html>"""
