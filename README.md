# Venue Playlist

Create and refresh a Spotify playlist with up to three tracks per artist at upcoming shows. New playlists are public by default.

## Setup

Start with the URL of a venue’s upcoming-events page that uses the TicketWeb/Event Discovery layout.

1. Install uv, then run this command from the repository folder. [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/)

   ```sh
   uv sync
   ```

   <details>
   <summary>Install with pip instead</summary>

   Install Python 3.10 or later and run these commands from the repository folder.

   ```sh
   python -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```

   With the virtual environment activated, use `venue-playlist` in place of `uv run venue-playlist` in the commands below.

   </details>

2. Create or select a Personal app. In the app settings, add the following redirect URI and save. [Spotify Developer Dashboard](https://developer.spotify.com/dashboard)

   ```text
   http://127.0.0.1:8765/callback
   ```

   Copy the app’s Client ID. It’s the only credential from the dashboard that the app needs.

   Personal apps are for personal, non-commercial use. The app owner needs Spotify Premium. Anyone else who wants to use the app must be added on its User Management page, which allows up to five additional users. For wider or commercial use, see [Spotify’s Business application](https://developer.spotify.com/business/apply).

3. Copy `.env.example` to `.env` in the repository folder.

   ```sh
   cp .env.example .env
   ```

   Set these three required values in `.env`.

   - `WEBSITE_URL` is the venue’s upcoming-events URL.
   - `SPOTIFY_CLIENT_ID` is the Client ID from step 2.
   - `PLAYLIST_NAME` is the name to give the new playlist.

   Set `PLAYLIST_PRIVATE=true` to create a private playlist. Anyone with a link can open a public playlist. The owner of a private playlist can invite others to open it. To rename a playlist or change its visibility after creation, use Spotify.

4. Run the app. When Spotify asks you to sign in, approve access and return to the terminal. Port 8765 must be free, and the browser must run on the same computer as the app.

   **Each update replaces the managed playlist’s contents.** It discards manual additions and changes to track order, and turns off collaborative editing if it was enabled.

   ```sh
   uv run venue-playlist
   ```

Run the same command whenever you want to refresh the playlist. Use `uv run venue-playlist --dry-run` to preview artist and track counts and see any artists that would be removed, without changing the playlist. A dry run uses the Spotify API, may prompt you to sign in, and can save authorization tokens and track lookups under `.venue-playlist/`.

## How it works

The app follows the listing pages and reads each event’s artist section, including opening acts. It uses calendar links to skip shows before your computer’s local date and sort upcoming shows by date and time. Shows without a calendar date come last, in the site’s order. An artist playing multiple shows appears at their earliest show, and each track appears only once.

The app uses the venue’s Spotify artist link when available. Otherwise, it searches by name, uses the first exact match, and reports any ambiguity. It selects tracks in Spotify search order, checking up to 30 results for distinct, available tracks credited to the artist. A track can count toward each artist credited on it. Non-musical events, unmatched artists, and limited search results can mean fewer tracks. Check the playlist for incorrect matches, since the app can miss website changes and mislabeled artists.

The first sync creates a dedicated playlist with collaborative editing off. Later runs reuse selected tracks, add new artists, and remove artists who are no longer listed. The app searches again for artists with fewer than three tracks.

## Local files

The `.venue-playlist/` folder in the current directory holds the playlist ID, selected track IDs, and Spotify authorization tokens. On systems that support Unix permissions, only the owner can access the folder and read or write its files. Git ignores this folder and `.env`.

The app saves track lookups as it goes so it can reuse them after a quota error. After a successful sync, it keeps the current artists’ track IDs solely to speed up later syncs and reduce API requests. It refreshes access tokens automatically and asks you to sign in again if Spotify rejects the refresh token.

Keep `.venue-playlist/` to refresh the same playlist. To create a new playlist, move or delete `.venue-playlist/state.json` and run the app again.

## Spotify permissions

The app uses Spotify’s Personal-tier endpoints. It requests a single playlist permission, `playlist-modify-public` for a public playlist or `playlist-modify-private` for a private one. The permission applies to all your playlists with that visibility. The app updates only the playlist it created and asks you to sign in again if it needs a different permission. It links to the playlist in Spotify, where you can view artwork, artist profiles, and track details.

## Troubleshooting

- **Venue page error.** Check that the URL points to the upcoming-events page and that its event pages still have artist sections. The sync stops if it cannot read the pages or find the expected layout.
- **Spotify 403.** Check the app owner’s Premium subscription, the signed-in user’s entry on the app’s User Management page, and the permissions granted during sign-in.
- **Spotify rate limit or quota error.** The app retries temporary rate limits. If it reports a developer-account quota error, wait for the quota to reset before retrying.
- **Interrupted playlist update.** Run the same sync command again to repair the playlist.
