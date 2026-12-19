"""Spotify Personal Web API client and local PKCE login."""
from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlparse
import webbrowser

import requests

API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"
REDIRECT = "http://127.0.0.1:8765/callback"


def write_private(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    temporary = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def read_json(path: Path) -> dict:
    try:
        if not path.exists():
            return {}
        with path.open(encoding="utf-8") as f:
            result = json.load(f)
        if not isinstance(result, dict):
            raise ValueError("expected an object")
        return result
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Cannot read {path}: {exc}") from exc


def request(method: str, url: str, **kwargs) -> requests.Response:
    for attempt in range(4):
        try:
            response = requests.request(method, url, timeout=30, **kwargs)
        except requests.RequestException as exc:
            raise RuntimeError(f"Could not reach Spotify: {exc}") from exc
        if response.status_code == 429:
            try:
                body = response.json()
            except ValueError:
                body = {}
            error = body.get("error", {}) if isinstance(body, dict) else {}
            reason = body.get("reason") if isinstance(body, dict) else None
            if isinstance(error, dict):
                reason = reason or error.get("reason")
            if reason == "QUOTA_EXCEEDED":
                retry_after = response.headers.get("Retry-After")
                wait = f" Wait at least {retry_after} seconds before retrying." if retry_after and retry_after.isdigit() else " Try again after the quota resets."
                raise RuntimeError("Spotify developer-account quota exceeded. Stop using the affected endpoint." + wait)
            if attempt == 3:
                raise RuntimeError("Spotify rate limit persisted after retries. Try again later.")
            try:
                delay = max(0, int(response.headers.get("Retry-After", "1")))
            except ValueError:
                delay = 1
            print(f"Spotify rate limited the request; waiting {delay} seconds.")
            time.sleep(delay)
            continue
        return response
    raise AssertionError("unreachable")


def check(response: requests.Response) -> dict:
    if response.status_code >= 400:
        hints = {
            400: "Invalid request; check your configuration and Spotify app settings.",
            401: "Authorization expired or was rejected; sign in again.",
            403: "The user may not be on the app's User Management allowlist, the app owner may not have Premium, or a required scope may be missing.",
            404: "The Spotify resource was not found or is not accessible.",
            429: "Spotify request limit exceeded.",
        }
        detail = ""
        try:
            body = response.json()
            err = body.get("error", {}) if isinstance(body, dict) else {}
            if isinstance(err, dict):
                detail = str(err.get("message", ""))
            elif isinstance(err, str):
                detail = str(body.get("error_description", err))
        except ValueError:
            pass
        raise RuntimeError(f"Spotify HTTP {response.status_code}: {hints.get(response.status_code, 'Spotify could not complete the request.')} {detail}".strip())
    if not response.content:
        return {}
    try:
        result = response.json()
    except ValueError as exc:
        raise RuntimeError("Spotify returned invalid JSON.") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Spotify returned an unexpected response.")
    return result


class Spotify:
    def __init__(self, client_id: str, token_path: Path):
        self.client_id, self.token_path = client_id, token_path
        self.token = read_json(token_path)
        if self.token.get("client_id") != client_id:
            self.token = {}
        self.required_scope: str | None = None
        self.cache: dict[tuple, dict] = {}

    def save_token(self, data: dict) -> None:
        if not data.get("access_token"):
            raise RuntimeError("Spotify returned an incomplete token response; sign in again.")
        data["refresh_token"] = data.get("refresh_token") or self.token.get("refresh_token")
        data["expires_at"] = time.time() + int(data.get("expires_in", 3600))
        data["client_id"] = self.client_id
        self.token = data
        write_private(self.token_path, data)

    def refresh(self) -> bool:
        refresh_token = self.token.get("refresh_token")
        if not refresh_token:
            return False
        response = request("POST", f"{ACCOUNTS}/api/token", data={
            "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": self.client_id,
        })
        if response.status_code in (400, 401):
            return False
        data = check(response)
        if "scope" not in data and "scope" in self.token:
            data["scope"] = self.token["scope"]
        self.save_token(data)
        return True

    def authorize(self) -> None:
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(32)
        params = {"client_id": self.client_id, "response_type": "code", "redirect_uri": REDIRECT,
                  "state": state, "code_challenge_method": "S256", "code_challenge": challenge}
        if self.required_scope:
            params["scope"] = self.required_scope
        result = {}

        class Callback(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlparse(self.path)
                values = parse_qs(parsed.query)
                if parsed.path != "/callback" or values.get("state", [""])[0] != state:
                    self.send_error(400, "Invalid callback")
                    return
                result.update({key: value[0] for key, value in values.items()})
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"You may close this tab and return to the terminal.")

            def log_message(self, *args):
                pass

        try:
            server = HTTPServer(("127.0.0.1", 8765), Callback)
        except OSError as exc:
            raise RuntimeError(f"Cannot listen on {REDIRECT}: {exc}") from exc
        with server:
            server.timeout = 1
            url = f"{ACCOUNTS}/authorize?{urlencode(params)}"
            print(f"Open this Spotify authorization URL if your browser does not open:\n{url}")
            webbrowser.open(url)
            deadline = time.monotonic() + 300
            while not result and time.monotonic() < deadline:
                server.handle_request()
        if not result.get("code"):
            raise RuntimeError(f"Spotify authorization failed or timed out: {result.get('error', 'no callback received')}")
        response = request("POST", f"{ACCOUNTS}/api/token", data={
            "client_id": self.client_id, "grant_type": "authorization_code", "code": result["code"],
            "redirect_uri": REDIRECT, "code_verifier": verifier,
        })
        self.save_token(check(response))

    def ensure_token(self, force: bool = False) -> None:
        granted = (self.token.get("scope") or "").split()
        if self.required_scope and self.required_scope not in granted:
            visibility = "public" if self.required_scope == "playlist-modify-public" else "private"
            print(f"Spotify needs permission for this app to modify your {visibility} playlists. The permission applies to all your {visibility} playlists.")
            self.authorize()
        elif force or not self.token.get("access_token") or self.token.get("expires_at", 0) <= time.time() + 60:
            if not self.refresh():
                print("Spotify sign-in is required.")
                self.authorize()
        if self.required_scope and self.required_scope not in (self.token.get("scope") or "").split():
            raise RuntimeError("Spotify did not grant the required playlist permission. Sign in again and approve it.")

    def api(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> dict:
        key = (path, tuple(sorted((params or {}).items())))
        if method == "GET" and key in self.cache:
            return self.cache[key]
        self.ensure_token()
        for attempt in range(2):
            response = request(method, API + path, params=params, json=body,
                               headers={"Authorization": f"Bearer {self.token['access_token']}"})
            if response.status_code == 401 and attempt == 0:
                self.ensure_token(force=True)
                continue
            result = check(response)
            if method == "GET":
                self.cache[key] = result
            return result
        raise RuntimeError("Spotify authorization failed after reauthorization.")
