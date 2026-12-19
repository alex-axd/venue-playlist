# Shows Playlist

Create a public Spotify playlist with up to three songs per artist at upcoming shows, then run the same command later to refresh it.

## Setup

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then install the app from this folder:

   ```sh
   uv sync
   ```

   <details>
   <summary>Install with pip instead</summary>

   Install Python 3.10 or later, then run:

   ```sh
   python -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```

   With the virtual environment activated, use `shows-playlist` in place of `uv run shows-playlist` in the commands below.

   </details>

2. Create or select a Personal app in the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard). In its settings, add this exact Redirect URI and save:

   ```text
   http://127.0.0.1:8765/callback
   ```

   Copy the app's Client ID. A Client Secret is not needed. Personal apps are for personal, non-commercial use: the app owner needs Spotify Premium and any other user must be added to the app's User Management page. A Personal app allows up to five added users. For wider or commercial use see [Spotify's Business application](https://developer.spotify.com/business/apply).

3. Copy `.env.example` to `.env` in this folder and set `WEBSITE_URL`, `SPOTIFY_CLIENT_ID`, and `PLAYLIST_NAME`. The app requires all three values and reports an error if `.env` is missing or incomplete. New playlists are public by default; set `PLAYLIST_PRIVATE=true` to create a private playlist. Anyone with a link can open a public playlist; a private playlist can be opened by its owner and invited people. The app never creates a collaborative playlist and disables collaborative editing if it was turned on for the managed playlist.

   ```sh
   cp .env.example .env
   ```

4. Run the app. It opens Spotify to sign in; approve access and return to the terminal. Port 8765 must be free and the browser must run on the same computer as the app.

   ```sh
   uv run shows-playlist
   ```

Run the same command whenever you want to update. Run `uv run shows-playlist --dry-run` to see the performer and song counts and removed performers without changing the playlist. A dry run may still require Spotify sign-in and uses Spotify API requests.

## How it works

The app follows all listing pages and reads every artist in each event's artist section, including opening acts. Songs are ordered by show date and time, with the next show first. An artist playing more than one show appears at their earliest show, and duplicate songs appear only once. Shows without a calendar date come after dated shows, in the site's order. It uses a venue-provided Spotify artist link when available, and otherwise searches by name. Name searches require an exact match; ambiguous names use the first result and are reported. Non-musical events, artists without a matching Spotify profile, and artists with fewer than three distinct available tracks in the first 30 search results can lead to fewer songs. Spotify search ranking is used to select songs, and co-credited tracks may count for multiple artists. Check the resulting playlist for incorrect matches.

The app reuses each artist's chosen Spotify track IDs on later runs, adds new artists, and removes artists who are no longer listed. If an artist has fewer than three tracks, it tries again on the next run. A dedicated playlist is created on the first run. **The app manages its entire contents**: each update replaces them, so manual additions and ordering will be lost. If an update is interrupted, run it again to repair the playlist. The app stops instead of updating when listing pages cannot be read or their expected structure is missing. It cannot detect every possible change to a website's content or a mislabeled artist.

`WEBSITE_URL` is configurable in `.env`. An event's date is checked against the computer's local date when its calendar link supplies one; otherwise it is assumed to be upcoming because it appeared in the site's upcoming listings. `PLAYLIST_NAME` and `PLAYLIST_PRIVATE` apply when creating a playlist. Changing them later does not rename or change the visibility of an existing playlist; use Spotify to make those changes.

The `.shows-playlist/` folder in the current directory contains the playlist ID, selected track IDs, and Spotify authorization tokens. The folder is owner-only and files are owner-readable/writable on systems that support Unix permissions; protect your computer account and backups. The access token is refreshed automatically, and sign-in is requested again when refresh fails. Both this folder and `.env` are excluded from Git. Completed lookups are saved as the run progresses so a retry can resume after a quota error. After a successful sync, only the current artists' track IDs are retained to support future syncs and reduce API calls; they are not used for machine learning. To create a new playlist, move or delete `.shows-playlist/state.json` and run again. Retain the folder to keep updating the same playlist.

On a Spotify 403, check the app owner's Premium subscription, the user's allowlist entry, and granted permissions. Spotify may rate-limit requests or enforce a developer-account quota; quota errors stop the sync and require waiting for the quota to reset. The app uses Spotify's Personal-tier endpoints. Spotify requires `playlist-modify-public` or `playlist-modify-private` to update a public or private playlist, respectively. The permission applies to all your playlists with that visibility, although this app updates only its own playlist. It does not grant other people editing access. The app does not request `playlist-read-collaborative` or `playlist-read-private`. If the required permission changes, Spotify asks you to sign in again. The app does not display Spotify artwork, artist profiles, or track metadata; it links to the playlist in Spotify.
