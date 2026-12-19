"""Create or refresh a dedicated concert playlist on Spotify."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys
import unicodedata
from urllib.parse import urlparse

from dotenv import dotenv_values

from .site import Artist, collect_artists
from .spotify import Spotify, read_json, write_private

STATE_DIR = Path(".shows-playlist")


@dataclass
class Config:
    website: str
    client_id: str
    playlist_name: str
    playlist_private: bool = False


def load_config(path: Path = Path(".env")) -> Config:
    if not path.is_file():
        raise RuntimeError("No local .env found. Copy .env.example to .env and configure it before running.")
    values = dotenv_values(path)
    required = ("WEBSITE_URL", "SPOTIFY_CLIENT_ID", "PLAYLIST_NAME")
    missing = [key for key in required if not (values.get(key) or "").strip()]
    if missing:
        raise RuntimeError(f"Set the following values in your local .env: {', '.join(missing)}.")
    website, client_id, name = ((values[key] or "").strip() for key in required)
    try:
        parsed = urlparse(website)
    except ValueError as exc:
        raise RuntimeError("WEBSITE_URL in .env must be an http(s) URL.") from exc
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise RuntimeError("WEBSITE_URL in .env must be an http(s) URL.")
    if not client_id or client_id == "your_spotify_client_id":
        raise RuntimeError("Set SPOTIFY_CLIENT_ID in your local .env. Find it in the Spotify Developer Dashboard.")
    private = (values.get("PLAYLIST_PRIVATE") or "").strip().lower() if "PLAYLIST_PRIVATE" in values else "false"
    if private not in ("true", "false"):
        raise RuntimeError("PLAYLIST_PRIVATE in .env must be true or false.")
    return Config(website, client_id, name, playlist_private=private == "true")


def normalized(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def find_tracks(spotify: Spotify, artist: Artist) -> tuple[str, list[str]] | None:
    if artist.spotify_id:
        profile = spotify.api("GET", f"/artists/{artist.spotify_id}")
        artist_id, name = profile.get("id"), profile.get("name")
        if not artist_id or not name:
            raise RuntimeError(f"Spotify returned an incomplete artist profile for {artist.name}.")
    else:
        response = spotify.api("GET", "/search", params={"q": artist.name, "type": "artist", "limit": 10})
        candidates = response.get("artists", {}).get("items", [])
        exact = [item for item in candidates if normalized(item.get("name", "")) == normalized(artist.name)]
        if not exact:
            print(f"  No exact Spotify artist match for {artist.name}; skipped.")
            return None
        if len(exact) > 1:
            print(f"  Multiple Spotify artists named {artist.name}; using the first result. Check the playlist.")
        artist_id, name = exact[0]["id"], exact[0]["name"]
    uris: list[str] = []
    seen_names: set[str] = set()
    safe_name = name.replace('"', '')
    for offset in (0, 10, 20):
        result = spotify.api("GET", "/search", params={"q": f'artist:"{safe_name}"', "type": "track", "limit": 10, "offset": offset})
        page = result.get("tracks", {})
        for track in page.get("items", []):
            if not any(a.get("id") == artist_id for a in track.get("artists", [])):
                continue
            track_name = normalized(track.get("name", ""))
            uri = track.get("uri", "")
            if track_name and track_name not in seen_names and uri.startswith("spotify:track:") and track.get("is_playable") is not False:
                seen_names.add(track_name)
                uris.append(uri)
                if len(uris) == 3:
                    return artist_id, uris
        if not page.get("next"):
            break
    if len(uris) < 3:
        print(f"  Only {len(uris)} distinct available tracks found for {artist.name} in the first 30 results.")
    return (artist_id, uris) if uris else None


def plan(spotify: Spotify, artists: list[Artist], cached: dict, on_cache=None) -> tuple[list[str], dict]:
    updated, uris, seen = {}, [], set()
    for artist in artists:
        key = normalized(artist.name)
        entry = cached.get(key)
        valid = (isinstance(entry, dict) and isinstance(entry.get("uris"), list)
                 and bool(entry.get("id")) and bool(entry.get("uris")))
        changed_link = valid and artist.spotify_id and artist.spotify_id != entry.get("id")
        if not valid or changed_link or len(entry["uris"]) < 3:
            print(f"  Finding songs for {artist.name}...")
            # Retry incomplete selections while keeping the previously identified
            # artist, unless the venue has supplied a different Spotify link.
            query = Artist(artist.name, entry["id"]) if valid and not changed_link else artist
            found = find_tracks(spotify, query)
            if not found:
                if not valid or changed_link:
                    continue
                print(f"  Keeping the previous selection for {artist.name}.")
            elif not valid or changed_link or len(found[1]) >= len(entry["uris"]):
                entry = {"id": found[0], "uris": found[1]}
                if on_cache:
                    on_cache(key, entry)
        updated[key] = entry
        for uri in entry["uris"]:
            if isinstance(uri, str) and uri.startswith("spotify:track:") and uri not in seen:
                seen.add(uri)
                uris.append(uri)
    if not uris:
        raise RuntimeError("No Spotify tracks could be matched; no playlist changes were made.")
    return uris, updated


def sync(config: Config, dry_run: bool) -> None:
    artists = collect_artists(config.website)
    state_path = STATE_DIR / "state.json"
    state = read_json(state_path)
    if state and (state.get("website") != config.website or state.get("client_id") != config.client_id):
        raise RuntimeError("Your website or Spotify Client ID differs from the saved playlist. Move or delete .shows-playlist/state.json to create a separate playlist.")
    spotify = Spotify(config.client_id, STATE_DIR / "token.json")
    playlist_id = state.get("playlist_id")
    collaborative = False
    if playlist_id:
        playlist = spotify.api("GET", f"/playlists/{playlist_id}", params={"fields": "public,collaborative"})
        public = playlist.get("public")
        if not isinstance(public, bool):
            raise RuntimeError("Spotify did not report the existing playlist's visibility; cannot safely update it.")
        collaborative = playlist.get("collaborative")
        if not isinstance(collaborative, bool):
            raise RuntimeError("Spotify did not report whether the existing playlist is collaborative; cannot safely update it.")
    else:
        public = not config.playlist_private
    spotify.required_scope = "playlist-modify-public" if public else "playlist-modify-private"
    old = state.get("artists", {})
    pending = state.get("pending_artists", {})
    def save_lookup(key, entry):
        pending[key] = entry
        state.update({"pending_artists": pending, "website": config.website, "client_id": config.client_id})
        write_private(state_path, state)
    uris, cache = plan(spotify, artists, {**old, **pending}, save_lookup)
    removed = sorted(set(old) - set(cache))
    print(f"Found {len(artists)} performers; matched {len(cache)} with {len(uris)} unique songs.")
    if removed:
        print(f"Removed performers: {', '.join(removed)}")
    if dry_run:
        if collaborative:
            print("The existing playlist is collaborative; a sync will disable collaboration.")
        print("Dry run: playlist was not changed.")
        return
    if collaborative:
        spotify.api("PUT", f"/playlists/{playlist_id}", body={"collaborative": False})
        print("Disabled collaborative editing on the existing playlist.")
    if not playlist_id:
        try:
            playlist = spotify.api("POST", "/me/playlists", body={"name": config.playlist_name, "public": public, "collaborative": False,
                "description": "Upcoming concert artists, maintained by Shows Playlist."})
        except RuntimeError as exc:
            raise RuntimeError(f"Playlist creation failed. If the connection was interrupted, check your Spotify library before retrying. {exc}") from exc
        playlist_id = playlist.get("id")
        if not playlist_id:
            raise RuntimeError("Spotify did not return the new playlist ID. Check your Spotify library before retrying.")
        state.update({"playlist_id": playlist_id, "website": config.website, "client_id": config.client_id})
        write_private(state_path, state)
    path = f"/playlists/{playlist_id}/items"
    try:
        spotify.api("PUT", path, body={"uris": uris[:100]})
        for offset in range(100, len(uris), 100):
            spotify.api("POST", path, body={"uris": uris[offset:offset + 100]})
    except RuntimeError as exc:
        raise RuntimeError(f"Playlist update was interrupted and may be incomplete. Run the sync again to repair it. {exc}") from exc
    state.update({"artists": cache, "website": config.website, "client_id": config.client_id})
    state.pop("pending_artists", None)
    write_private(state_path, state)
    print(f"Updated Spotify playlist: https://open.spotify.com/playlist/{playlist_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync a Spotify playlist with upcoming concert artists.")
    parser.add_argument("--dry-run", action="store_true", help="find artists and tracks without changing the playlist")
    args = parser.parse_args()
    try:
        sync(load_config(), args.dry_run)
    except (RuntimeError, OSError, EOFError, KeyboardInterrupt) as exc:
        print(f"Error: {exc or 'interrupted'}", file=sys.stderr)
        raise SystemExit(1) from exc
