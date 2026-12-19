"""Read TicketWeb/Event Discovery listings and their artist sections."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import parse_qs, urljoin, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re

import requests
from bs4 import BeautifulSoup


@dataclass(frozen=True)
class Artist:
    name: str
    spotify_id: str | None = None


def same_origin(base: str, target: str) -> bool:
    a, b = urlparse(base), urlparse(target)
    return (a.scheme, a.netloc) == (b.scheme, b.netloc)


def fetch(url: str) -> BeautifulSoup:
    try:
        response = requests.get(url, timeout=30, headers={"User-Agent": "ShowsPlaylist/1.0 (concert playlist sync)"})
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(f"Could not load concert page {url}: {exc}") from exc
    return BeautifulSoup(response.text, "html.parser")


def event_links(base: str) -> list[str]:
    current = base
    visited, events = set(), []
    while current:
        if current in visited or len(visited) >= 100:
            raise RuntimeError("The concert site's pagination loops or exceeds 100 pages; no playlist changes were made.")
        visited.add(current)
        soup = fetch(current)
        listings = soup.select(".tw-plugin-upcoming-event-list .tw-section .tw-name a")
        if not listings:
            raise RuntimeError(f"No event listings found at {current}. The site layout may have changed; no playlist changes were made.")
        for link in listings:
            url = urljoin(current, link.get("href", ""))
            if not same_origin(base, url):
                raise RuntimeError(f"Event link points to another site: {url}")
            if url not in events:
                events.append(url)
        next_link = soup.select_one(".tm-paginate a.next.page-numbers")
        current = urljoin(current, next_link["href"]) if next_link and next_link.get("href") else None
        if current and not same_origin(base, current):
            raise RuntimeError(f"Pagination points to another site: {current}")
    return events


def event_start(soup: BeautifulSoup, url: str) -> datetime | None:
    """Return the event's local start, or None when the page has no date."""
    # The detail page's calendar link carries the year, unlike the listing date.
    calendar = soup.select_one('a[href*="google.com/calendar/event"]')
    if not calendar:
        return None
    params = parse_qs(urlparse(calendar.get("href", "")).query)
    dates = params.get("dates", [])
    if not dates:
        return None
    try:
        value = dates[0].split("/", 1)[0]
        if re.fullmatch(r"\d{8}", value):
            fmt = "%Y%m%d"
        elif re.fullmatch(r"\d{8}T\d{6}", value):
            fmt = "%Y%m%dT%H%M%S"
        elif re.fullmatch(r"\d{8}T\d{6}(?:Z|[+-]\d{2}:?\d{2})", value):
            fmt = "%Y%m%dT%H%M%S%z"
        else:
            raise ValueError("invalid calendar date")
        start = datetime.strptime(value, fmt)
    except ValueError as exc:
        raise RuntimeError(f"Cannot parse event date on {url}") from exc
    if start.tzinfo is not None:
        timezone = params.get("ctz", [None])[0]
        try:
            zone = ZoneInfo(timezone) if timezone else None
        except (ZoneInfoNotFoundError, ValueError):
            zone = None
        start = start.astimezone(zone).replace(tzinfo=None)
    return start


def event_artists(soup: BeautifulSoup, url: str, today: date) -> list[Artist]:
    start = event_start(soup, url)
    if start is not None and start.date() < today:
        return []
    section = soup.select_one("#tw-responsive .artist-list")
    if section is None:
        raise RuntimeError(f"Artist section missing on {url}; the page may have changed. No playlist changes were made.")
    rows = section.select(".row")
    if not rows:
        raise RuntimeError(f"Artist section is empty on {url}; no playlist changes were made.")
    artists = []
    for row in rows:
        heading = row.select_one("h4")
        if heading is None or not heading.get_text(" ", strip=True):
            raise RuntimeError(f"Artist name missing on {url}; no playlist changes were made.")
        name = heading.get_text(" ", strip=True)
        spotify = row.select_one('a[href*="open.spotify.com/artist/"]')
        match = re.search(r"open\.spotify\.com/artist/([A-Za-z0-9]+)", spotify.get("href", "")) if spotify else None
        artists.append(Artist(name, match.group(1) if match else None))
    return artists


def collect_artists(url: str, today: date | None = None) -> list[Artist]:
    today = today or date.today()
    links = event_links(url)
    print(f"Found {len(links)} events. Reading performer lists...")
    events: list[tuple[datetime | None, list[Artist]]] = []
    for link in links:
        page = fetch(link)
        start = event_start(page, link)
        performers = event_artists(page, link, today)
        if performers:
            events.append((start, performers))
    if any(start is None for start, _ in events):
        print("Some shows have no calendar date; their artists will appear after dated shows.")
    # Stable sorting preserves the website's order for equal or unknown dates.
    events.sort(key=lambda event: (event[0] is None, event[0] or datetime.max))
    artists: dict[str, Artist] = {}
    for _, performers in events:
        for artist in performers:
            key = artist.name.casefold()
            if key not in artists or (artist.spotify_id and not artists[key].spotify_id):
                artists[key] = artist
    if not artists:
        raise RuntimeError("No upcoming performers found; no playlist changes were made.")
    return list(artists.values())
