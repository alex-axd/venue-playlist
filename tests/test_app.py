from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from shows_playlist import Config, find_tracks, load_config, plan, sync
from shows_playlist.site import Artist, collect_artists, event_artists, event_links, event_start
from shows_playlist.spotify import Spotify, request, write_private, read_json


def soup(html):
    return BeautifulSoup(html, "html.parser")


class ConfigTests(TestCase):
    def test_missing_env_errors_without_creating_a_file(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            with self.assertRaisesRegex(RuntimeError, "No local .env found"):
                load_config(path)
            self.assertFalse(path.exists())

    def test_missing_and_blank_values_are_reported(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            values = {"WEBSITE_URL": "https://example.org/", "SPOTIFY_CLIENT_ID": "client", "PLAYLIST_NAME": "Shows"}
            for key in values:
                for value in (None, "", "   "):
                    with self.subTest(key=key, value=value):
                        entries = {**values, key: value}
                        path.write_text("\n".join(f'{name}={item!r}' for name, item in entries.items() if item is not None))
                        with self.assertRaisesRegex(RuntimeError, key):
                            load_config(path)

    def test_valid_env_is_loaded_and_invalid_url_is_rejected(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            path.write_text('WEBSITE_URL=" https://example.org/ "\nSPOTIFY_CLIENT_ID=client\nPLAYLIST_NAME=" Shows "\n')
            self.assertEqual(load_config(path), Config("https://example.org/", "client", "Shows"))
            path.write_text('WEBSITE_URL=invalid\nSPOTIFY_CLIENT_ID=client\nPLAYLIST_NAME=Shows\n')
            with self.assertRaisesRegex(RuntimeError, "WEBSITE_URL"):
                load_config(path)

    def test_playlist_visibility_defaults_to_public_and_validates_values(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            base = 'WEBSITE_URL=https://example.org/\nSPOTIFY_CLIENT_ID=client\nPLAYLIST_NAME=Shows\n'
            for flag, private in ((None, False), ("false", False), ("TRUE", True)):
                with self.subTest(flag=flag):
                    path.write_text(base + (f"PLAYLIST_PRIVATE={flag}\n" if flag is not None else ""))
                    self.assertEqual(load_config(path).playlist_private, private)
            for flag in ("", "yes", "invalid"):
                with self.subTest(flag=flag):
                    path.write_text(base + f"PLAYLIST_PRIVATE={flag}\n")
                    with self.assertRaisesRegex(RuntimeError, "PLAYLIST_PRIVATE"):
                        load_config(path)


class SiteTests(TestCase):
    def test_all_artists_with_and_without_links_and_date(self):
        page = soup('''<a href="https://www.google.com/calendar/event?dates=20300102T190000/20300102T200000"></a>
          <div id="tw-responsive"><div class="artist-list">
          <div class="row"><h4><a>Headliner &amp; Co</a></h4><a href="https://open.spotify.com/artist/abc123">Spotify</a></div>
          <div class="row"><h4><a>Opening Act</a></h4></div></div></div>''')
        artists = event_artists(page, "https://example.org/event", date(2030, 1, 1))
        self.assertEqual(artists, [Artist("Headliner & Co", "abc123"), Artist("Opening Act")])
        self.assertEqual(event_artists(page, "https://example.org/event", date(2030, 1, 3)), [])

    def test_missing_artist_section_aborts(self):
        with self.assertRaisesRegex(RuntimeError, "Artist section missing"):
            event_artists(soup("<html></html>"), "https://example.org/event", date.today())
        with self.assertRaisesRegex(RuntimeError, "Artist section is empty"):
            event_artists(soup('<div id="tw-responsive"><div class="artist-list"></div></div>'), "https://example.org/event", date.today())

    def test_follow_next_page_and_fail_on_missing_list(self):
        first = soup('<div class="tw-plugin-upcoming-event-list"><div class="tw-section"><div class="tw-name"><a href="/a">A</a></div></div></div><div class="tm-paginate"><a class="next page-numbers" href="/page/2">Next</a></div>')
        second = soup('<div class="tw-plugin-upcoming-event-list"><div class="tw-section"><div class="tw-name"><a href="/b">B</a></div></div></div>')
        with patch("shows_playlist.site.fetch", side_effect=[first, second]):
            self.assertEqual(event_links("https://example.org/"), ["https://example.org/a", "https://example.org/b"])
        with patch("shows_playlist.site.fetch", side_effect=[first, soup("<html/>")]):
            with self.assertRaisesRegex(RuntimeError, "No event listings"):
                event_links("https://example.org/")

    def test_show_order_controls_track_order_and_repeat_artists_use_first_show(self):
        def show(start, *names):
            calendar = f'<a href="https://www.google.com/calendar/event?dates={start}/20301231T000000"></a>' if start else ""
            rows = "".join(f'<div class="row"><h4>{name}</h4></div>' for name in names)
            return soup(f'{calendar}<div id="tw-responsive"><div class="artist-list">{rows}</div></div>')

        pages = {
            "future": show("20300201T190000", "Shared", "Future"),
            "unknown": show(None, "Unknown"),
            "late": show("20300102T210000", "Later Today"),
            "early": show("20300102T180000", "Headliner", "Shared"),
            "past": show("20291231T190000", "Past"),
        }
        with patch("shows_playlist.site.event_links", return_value=list(pages)), patch("shows_playlist.site.fetch", side_effect=pages.get):
            artists = collect_artists("https://example.org/", date(2030, 1, 1))
        self.assertEqual([artist.name for artist in artists], ["Headliner", "Shared", "Later Today", "Future", "Unknown"])
        cache = {artist.name.casefold(): {"id": artist.name, "uris": [f"spotify:track:{artist.name}-{i}" for i in range(3)]} for artist in artists}
        tracks, _ = plan(object(), artists, cache)
        self.assertEqual(tracks, [uri for artist in artists for uri in cache[artist.name.casefold()]["uris"]])

    def test_later_spotify_link_does_not_move_earlier_artist(self):
        earlier = soup('<a href="https://www.google.com/calendar/event?dates=20300101T190000/20300101T210000"></a><div id="tw-responsive"><div class="artist-list"><div class="row"><h4>Shared</h4></div></div></div>')
        later = soup('<a href="https://www.google.com/calendar/event?dates=20300201T190000/20300201T210000"></a><div id="tw-responsive"><div class="artist-list"><div class="row"><h4>Shared</h4><a href="https://open.spotify.com/artist/abc">Spotify</a></div><div class="row"><h4>Future</h4></div></div></div>')
        with patch("shows_playlist.site.event_links", return_value=["later", "earlier"]), patch("shows_playlist.site.fetch", side_effect={"later": later, "earlier": earlier}.get):
            self.assertEqual(collect_artists("https://example.org/", date(2030, 1, 1)), [Artist("Shared", "abc"), Artist("Future")])

    def test_utc_calendar_dates_use_the_venue_timezone(self):
        page = soup('<a href="https://www.google.com/calendar/event?dates=20300103T010000Z/20300103T020000Z&amp;ctz=America%2FDenver"></a>')
        self.assertEqual(event_start(page, "https://example.org/"), datetime(2030, 1, 2, 18))
        with self.assertRaisesRegex(RuntimeError, "Cannot parse event date"):
            event_start(soup('<a href="https://www.google.com/calendar/event?dates=not-a-date"></a>'), "https://example.org/")


class SearchTests(TestCase):
    def test_unlinked_artist_lookup_and_track_artist_validation(self):
        class API:
            def api(self, method, path, *, params=None, body=None):
                if params["type"] == "artist":
                    return {"artists": {"items": [{"name": "An Opening Act", "id": "wrong"}, {"name": "Opening Act", "id": "right"}]}}
                return {"tracks": {"items": [
                    {"name": "Wrong", "uri": "spotify:track:0", "artists": [{"id": "wrong"}]},
                    *[{"name": str(i), "uri": f"spotify:track:{i}", "artists": [{"id": "right"}]} for i in range(1, 4)]], "next": None}}
        self.assertEqual(find_tracks(API(), Artist("Opening Act")), ("right", ["spotify:track:1", "spotify:track:2", "spotify:track:3"]))

    def test_venue_link_uses_id_even_if_name_differs(self):
        class API:
            def api(self, method, path, *, params=None, body=None):
                if path.startswith("/artists/"):
                    return {"id": "artistid", "name": "Spotify Name"}
                self.assert_query(params)
                return {"tracks": {"items": [{"name": str(i), "uri": f"spotify:track:{i}", "artists": [{"id": "artistid"}]} for i in range(3)], "next": None}}
            def assert_query(self, params):
                assert params["q"] == 'artist:"Spotify Name"'
        self.assertEqual(find_tracks(API(), Artist("Venue Name", "artistid"))[0], "artistid")

    def test_cached_tracks_are_reused_and_removed_artists_are_not_retained(self):
        old = {"performer": {"id": "id", "uris": ["spotify:track:1", "spotify:track:2", "spotify:track:3"]}, "departed": {"id": "other", "uris": ["spotify:track:4"]}}
        uris, cache = plan(object(), [Artist("Performer")], old)
        self.assertEqual(uris, ["spotify:track:1", "spotify:track:2", "spotify:track:3"])
        self.assertEqual(list(cache), ["performer"])

    def test_incomplete_cache_is_retried_and_retained_if_no_tracks_found(self):
        old = {"performer": {"id": "id", "uris": ["spotify:track:1"]}}
        with patch("shows_playlist.find_tracks", return_value=None) as search:
            uris, cache = plan(object(), [Artist("Performer")], old)
        self.assertEqual(uris, ["spotify:track:1"])
        self.assertEqual(cache, old)
        self.assertEqual(search.call_args.args[1], Artist("Performer", "id"))


class SpotifyTests(TestCase):
    def test_authorization_requests_only_the_selected_modify_scope(self):
        for scope in ("playlist-modify-public", "playlist-modify-private"):
            with self.subTest(scope=scope), TemporaryDirectory() as temp:
                spotify = Spotify("client", Path(temp) / "token.json")
                spotify.required_scope = scope
                with patch("shows_playlist.spotify.HTTPServer"), patch("shows_playlist.spotify.webbrowser.open", side_effect=RuntimeError("stop")) as browser:
                    with self.assertRaisesRegex(RuntimeError, "stop"):
                        spotify.authorize()
                query = parse_qs(urlparse(browser.call_args.args[0]).query)
                self.assertEqual(query["scope"], [scope])

    def test_public_only_token_prompts_for_private_permission(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "token.json"
            write_private(path, {"client_id": "client", "access_token": "old", "scope": "playlist-modify-public", "expires_at": 9999999999})
            spotify = Spotify("client", path)
            spotify.required_scope = "playlist-modify-private"
            def authorize():
                spotify.token = {"access_token": "new", "scope": "playlist-modify-private", "expires_at": 9999999999}
            with patch.object(spotify, "authorize", side_effect=authorize) as auth, patch.object(spotify, "refresh") as refresh:
                spotify.ensure_token()
            auth.assert_called_once()
            refresh.assert_not_called()

    def test_private_only_token_prompts_for_public_permission(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "token.json"
            write_private(path, {"client_id": "client", "access_token": "old", "scope": "playlist-modify-private", "expires_at": 9999999999})
            spotify = Spotify("client", path)
            spotify.required_scope = "playlist-modify-public"
            def authorize():
                spotify.token = {"access_token": "new", "scope": "playlist-modify-public", "expires_at": 9999999999}
            with patch.object(spotify, "authorize", side_effect=authorize) as auth, patch.object(spotify, "refresh") as refresh:
                spotify.ensure_token()
            auth.assert_called_once()
            refresh.assert_not_called()

    def test_refresh_keeps_existing_scopes_if_response_omits_them(self):
        class Response:
            status_code = 200
            content = b"json"
            def json(self): return {"access_token": "new", "expires_in": 3600}
        with TemporaryDirectory() as temp:
            path = Path(temp) / "token.json"
            write_private(path, {"client_id": "client", "access_token": "old", "refresh_token": "refresh", "scope": "playlist-modify-private", "expires_at": 1})
            spotify = Spotify("client", path)
            spotify.required_scope = "playlist-modify-private"
            with patch("shows_playlist.spotify.request", return_value=Response()), patch.object(spotify, "authorize") as auth:
                spotify.ensure_token()
            self.assertEqual(read_json(path)["scope"], "playlist-modify-private")
            auth.assert_not_called()

    def test_quota_exceeded_never_retries(self):
        class Response:
            status_code = 429
            headers = {"Retry-After": "1"}
            def json(self): return {"error": {"reason": "QUOTA_EXCEEDED"}}
        with patch("shows_playlist.spotify.requests.request", return_value=Response()) as call:
            with patch("shows_playlist.spotify.time.sleep") as sleep:
                with self.assertRaisesRegex(RuntimeError, "quota exceeded"):
                    request("GET", "https://api.spotify.com/v1/search")
                self.assertEqual(call.call_count, 1)
                sleep.assert_not_called()

    def test_rate_limit_waits_and_retries(self):
        class Response:
            def __init__(self, status): self.status_code, self.headers = status, {"Retry-After": "2"}
            def json(self): return {}
        with patch("shows_playlist.spotify.requests.request", side_effect=[Response(429), Response(200)]) as call:
            with patch("shows_playlist.spotify.time.sleep") as sleep:
                self.assertEqual(request("GET", "https://api.spotify.com/v1/search").status_code, 200)
                self.assertEqual(call.call_count, 2)
                sleep.assert_called_once_with(2)

    def test_sync_replaces_and_batches_and_prunes_cache(self):
        class API:
            calls = []
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                self.calls.append((method, path, body))
                if method == "GET": return {"public": False, "collaborative": False}
                return {}
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            tracks = [f"spotify:track:{i}" for i in range(103)]
            write_private(state_dir / "state.json", {"playlist_id": "list", "website": "https://example.org/", "client_id": "client", "artists": {"old": {"id": "old", "uris": ["spotify:track:old"]}}})
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.plan", return_value=(tracks, {"new": {"id": "new", "uris": tracks}})):
                sync(Config("https://example.org/", "client", "Shows"), False)
            writes = [c for c in API.calls if c[0] != "GET"]
            self.assertEqual([c[0] for c in writes], ["PUT", "POST"])
            self.assertEqual([len(c[2]["uris"]) for c in writes], [100, 3])
            self.assertEqual(list(read_json(state_dir / "state.json")["artists"]), ["new"])

    def test_failed_update_keeps_previous_cache_for_next_run(self):
        class API:
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                if method == "GET": return {"public": False, "collaborative": False}
                raise RuntimeError("network error")
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            old = {"playlist_id": "list", "website": "https://example.org/", "client_id": "client", "artists": {"old": {"id": "old", "uris": ["spotify:track:old"]}}}
            write_private(state_dir / "state.json", old)
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.plan", return_value=(["spotify:track:new"], {"new": {"id": "new", "uris": ["spotify:track:new"]}})):
                with self.assertRaisesRegex(RuntimeError, "may be incomplete"):
                    sync(Config("https://example.org/", "client", "Shows"), False)
            self.assertEqual(read_json(state_dir / "state.json"), old)

    def test_new_playlist_id_is_saved_before_tracks_are_written(self):
        class API:
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                if path == "/me/playlists":
                    self.assert_private(body)
                    return {"id": "newlist"}
                raise RuntimeError("network error")
            def assert_private(self, body):
                assert body["public"] is False
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.plan", return_value=(["spotify:track:new"], {"new": {"id": "new", "uris": ["spotify:track:new"]}})):
                with self.assertRaisesRegex(RuntimeError, "may be incomplete"):
                    sync(Config("https://example.org/", "client", "Shows", playlist_private=True), False)
            self.assertEqual(read_json(state_dir / "state.json")["playlist_id"], "newlist")

    def test_new_playlists_use_visibility_permission_and_disable_collaboration(self):
        class API:
            created = None
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                if path == "/me/playlists":
                    API.created = (body["public"], body["collaborative"], self.required_scope)
                    return {"id": "newlist"}
                return {}
        for private in (False, True):
            with self.subTest(private=private), TemporaryDirectory() as temp:
                with patch("shows_playlist.STATE_DIR", Path(temp)), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.plan", return_value=(["spotify:track:new"], {"new": {"id": "new", "uris": ["spotify:track:new"]}})):
                    sync(Config("https://example.org/", "client", "Shows", playlist_private=private), False)
                self.assertEqual(API.created, (not private, False, "playlist-modify-private" if private else "playlist-modify-public"))

    def test_existing_private_playlist_uses_private_permission(self):
        class API:
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                if method == "GET": return {"public": False, "collaborative": False}
                assert self.required_scope == "playlist-modify-private"
                self.assert_modify(method, path)
                return {}
            def assert_modify(self, method, path):
                assert method == "PUT" and path == "/playlists/list/items"
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            write_private(state_dir / "state.json", {"playlist_id": "list", "website": "https://example.org/", "client_id": "client", "artists": {}})
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.plan", return_value=(["spotify:track:new"], {"new": {"id": "new", "uris": ["spotify:track:new"]}})):
                sync(Config("https://example.org/", "client", "Shows"), False)

    def test_existing_public_playlist_uses_public_permission(self):
        class API:
            calls = []
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                API.calls.append((method, path, body))
                if method == "GET": return {"public": True, "collaborative": False}
                assert self.required_scope == "playlist-modify-public"
                return {}
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            write_private(state_dir / "state.json", {"playlist_id": "list", "website": "https://example.org/", "client_id": "client", "artists": {}})
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.plan", return_value=(["spotify:track:new"], {"new": {"id": "new", "uris": ["spotify:track:new"]}})):
                sync(Config("https://example.org/", "client", "Shows", playlist_private=True), False)
            self.assertEqual(API.calls[-1], ("PUT", "/playlists/list/items", {"uris": ["spotify:track:new"]}))

    def test_unknown_existing_visibility_stops_before_any_update(self):
        class API:
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                if method != "GET":
                    raise AssertionError("unexpected playlist update")
                return {"public": None}
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            write_private(state_dir / "state.json", {"playlist_id": "list", "website": "https://example.org/", "client_id": "client", "artists": {}})
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API):
                with self.assertRaisesRegex(RuntimeError, "did not report the existing playlist's visibility"):
                    sync(Config("https://example.org/", "client", "Shows"), False)

    def test_sync_disables_collaboration_before_updating_tracks(self):
        class API:
            calls = []
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                API.calls.append((method, path, body))
                if method == "GET": return {"public": False, "collaborative": True}
                return {}
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            write_private(state_dir / "state.json", {"playlist_id": "list", "website": "https://example.org/", "client_id": "client", "artists": {}})
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.plan", return_value=(["spotify:track:new"], {"new": {"id": "new", "uris": ["spotify:track:new"]}})):
                sync(Config("https://example.org/", "client", "Shows"), True)
                self.assertEqual([call[0] for call in API.calls], ["GET"])
                API.calls.clear()
                sync(Config("https://example.org/", "client", "Shows"), False)
            self.assertEqual(API.calls[1:], [
                ("PUT", "/playlists/list", {"collaborative": False}),
                ("PUT", "/playlists/list/items", {"uris": ["spotify:track:new"]}),
            ])

    def test_unknown_collaboration_state_stops_before_any_update(self):
        class API:
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                if method != "GET":
                    raise AssertionError("unexpected playlist update")
                return {"public": False}
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            write_private(state_dir / "state.json", {"playlist_id": "list", "website": "https://example.org/", "client_id": "client", "artists": {}})
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API):
                with self.assertRaisesRegex(RuntimeError, "did not report whether the existing playlist is collaborative"):
                    sync(Config("https://example.org/", "client", "Shows"), False)

    def test_failed_collaboration_change_does_not_modify_tracks(self):
        class API:
            calls = []
            def __init__(self, *args): pass
            def api(self, method, path, *, params=None, body=None):
                API.calls.append((method, path))
                if method == "GET": return {"public": False, "collaborative": True}
                raise RuntimeError("cannot disable collaboration")
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            write_private(state_dir / "state.json", {"playlist_id": "list", "website": "https://example.org/", "client_id": "client", "artists": {}})
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("New")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.plan", return_value=(["spotify:track:new"], {"new": {"id": "new", "uris": ["spotify:track:new"]}})):
                with self.assertRaisesRegex(RuntimeError, "cannot disable collaboration"):
                    sync(Config("https://example.org/", "client", "Shows"), False)
            self.assertEqual(API.calls, [("GET", "/playlists/list"), ("PUT", "/playlists/list")])

    def test_completed_lookups_survive_quota_failure(self):
        class API:
            def __init__(self, *args): pass
        with TemporaryDirectory() as temp:
            state_dir = Path(temp)
            found = ("id", ["spotify:track:1", "spotify:track:2", "spotify:track:3"])
            with patch("shows_playlist.STATE_DIR", state_dir), patch("shows_playlist.collect_artists", return_value=[Artist("First"), Artist("Second")]), patch("shows_playlist.Spotify", API), patch("shows_playlist.find_tracks", side_effect=[found, RuntimeError("quota exceeded")]):
                with self.assertRaisesRegex(RuntimeError, "quota exceeded"):
                    sync(Config("https://example.org/", "client", "Shows"), False)
            saved = read_json(state_dir / "state.json")
            self.assertEqual(saved["pending_artists"]["first"]["uris"], found[1])
            with patch("shows_playlist.find_tracks", return_value=found) as search:
                plan(object(), [Artist("First"), Artist("Second")], saved["pending_artists"])
            self.assertEqual(search.call_count, 1)
            self.assertEqual(search.call_args.args[1], Artist("Second"))


if __name__ == "__main__":
    main()
