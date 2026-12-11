"""Google SSO.

The browser gets an ID token directly from Google (via Google Identity
Services, no client secret involved). This module verifies that token once,
then issues our own short-lived session token so the rest of the API doesn't
depend on Google's token lifetime (Google ID tokens are meant to be verified
once server-side, not carried around as an ongoing session credential).
"""

import os
import time

import jwt
from fastapi import Header, HTTPException
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID")

# Optional defense-in-depth domain check even when the OAuth consent screen
# is already restricted to a Workspace org (e.g. "nypost.com"). Unset means
# no additional restriction beyond whatever the consent screen enforces.
GOOGLE_ALLOWED_DOMAIN = os.environ.get("GOOGLE_ALLOWED_DOMAIN")

APP_JWT_SECRET = os.environ.get("APP_JWT_SECRET")
APP_JWT_ALGORITHM = "HS256"
APP_JWT_TTL_SECONDS = float(os.environ.get("APP_JWT_TTL_SECONDS", str(8 * 60 * 60)))

_google_request = google_requests.Request()


def verify_google_credential(credential: str) -> dict:
    """Verify a Google ID token and return the user's profile claims.

    Raises ValueError if the token is invalid, expired, issued for a
    different client, or (when GOOGLE_ALLOWED_DOMAIN is set) not from the
    allowed Workspace domain.
    """
    if not GOOGLE_CLIENT_ID:
        raise ValueError("GOOGLE_CLIENT_ID is not configured on the server.")
    claims = id_token.verify_oauth2_token(credential, _google_request, GOOGLE_CLIENT_ID)
    if GOOGLE_ALLOWED_DOMAIN and claims.get("hd") != GOOGLE_ALLOWED_DOMAIN:
        raise ValueError(f"Account is not part of the {GOOGLE_ALLOWED_DOMAIN} organization.")
    return claims


def issue_app_token(claims: dict) -> str:
    """Issue our own short-lived session JWT from verified Google claims."""
    now = time.time()
    payload = {
        "sub": claims["email"],
        "name": claims.get("name", claims["email"]),
        "picture": claims.get("picture"),
        "iat": now,
        "exp": now + APP_JWT_TTL_SECONDS,
    }
    return jwt.encode(payload, APP_JWT_SECRET, algorithm=APP_JWT_ALGORITHM)


def decode_app_token(token: str) -> dict:
    """Decode and verify one of our own session tokens.

    Raises jwt.PyJWTError (expired, bad signature, malformed) on failure.
    """
    return jwt.decode(token, APP_JWT_SECRET, algorithms=[APP_JWT_ALGORITHM])


async def get_current_user(authorization: str = Header(None)) -> dict:
    """FastAPI dependency: require a valid session token on the request.

    Expects ``Authorization: Bearer <token>``.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        payload = decode_app_token(token)
    except jwt.PyJWTError as e:
        raise HTTPException(status_code=401, detail=f"Invalid or expired session: {e}")
    return {
        "email": payload["sub"],
        "name": payload.get("name"),
        "picture": payload.get("picture"),
    }
