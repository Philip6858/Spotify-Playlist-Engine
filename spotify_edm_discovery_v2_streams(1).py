import base64
import hashlib
import json
import re
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlencode, urlparse, parse_qs

import pandas as pd
import requests

# ============================================================
# SPOTIFY EDM DISCOVERY ENGINE - V2
#
# Goal:
#   Find EDM tracks and rank them by ALL-TIME Spotify streams.
#
# Important:
#   Spotify's Web API does not expose a public all-time stream
#   count for tracks. This prototype therefore uses:
#
#       1. Spotify Web API -> discover/match tracks
#       2. Kworb public artist pages -> stream counts
#
# Kworb is a third-party source, so its figures should be treated
# as an external stream-data source, not as a Spotify API field.
#
# This version DOES NOT modify any Spotify playlist.
# ============================================================

CLIENT_ID = "e8a1c9a17cff46c6a58351747ff76ed7"

REDIRECT_URI = "http://127.0.0.1:8888/callback"
PORT = 8888

# Spotify search currently returns at most 10 results per request.
SEARCH_QUERIES = [
    "genre:edm",
    "genre:electronic",
    "genre:dance",
    "genre:house",
    "genre:electro",
    "genre:trance",
    "genre:dubstep",
    "genre:techno",
]

RESULTS_PER_QUERY = 10

# Number of tracks to display after ranking.
TOP_N = 50

# Wait between external stream-data requests.
# This keeps requests deliberately slow and conservative.
REQUEST_DELAY_SECONDS = 1.0

KWORB_ARTIST_URL = "https://kworb.net/spotify/artist/{artist_id}_songs.html"


class CallbackHandler(BaseHTTPRequestHandler):
    received_url = None

    def do_GET(self):
        CallbackHandler.received_url = self.path

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()

        self.wfile.write(
            b"""
            <html>
            <body style="font-family:Arial;text-align:center;padding:50px">
                <h2>Spotify authorization received.</h2>
                <p>You can close this browser tab and return to Python.</p>
            </body>
            </html>
            """
        )

    def log_message(self, format, *args):
        pass


def make_code_verifier():
    return secrets.token_urlsafe(64)[:128]


def make_code_challenge(verifier):
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def authorize():
    if CLIENT_ID == "PASTE_YOUR_SPOTIFY_CLIENT_ID_HERE":
        raise RuntimeError(
            "Replace CLIENT_ID with the Client ID from your Spotify Developer Dashboard."
        )

    verifier = make_code_verifier()
    challenge = make_code_challenge(verifier)
    state = secrets.token_urlsafe(24)

    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "state": state,
        "scope": "user-read-private",
    }

    auth_url = (
        "https://accounts.spotify.com/authorize?"
        + urlencode(params)
    )

    CallbackHandler.received_url = None
    server = HTTPServer(("127.0.0.1", PORT), CallbackHandler)

    def listen():
        while CallbackHandler.received_url is None:
            server.handle_request()

    threading.Thread(target=listen, daemon=True).start()

    print("Opening Spotify authorization page...")
    webbrowser.open(auth_url)

    while CallbackHandler.received_url is None:
        time.sleep(0.2)

    server.server_close()

    query = parse_qs(urlparse(CallbackHandler.received_url).query)

    if query.get("state", [None])[0] != state:
        raise RuntimeError("Spotify authorization state mismatch.")

    if query.get("error", [None])[0]:
        raise RuntimeError(
            "Spotify authorization failed: "
            + query["error"][0]
        )

    code = query.get("code", [None])[0]

    if not code:
        raise RuntimeError("No authorization code was returned.")

    response = requests.post(
        "https://accounts.spotify.com/api/token",
        data={
            "client_id": CLIENT_ID,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        },
        timeout=30,
    )

    response.raise_for_status()
    return response.json()["access_token"]


def spotify_search(access_token, query):
    response = requests.get(
        "https://api.spotify.com/v1/search",
        headers={"Authorization": f"Bearer {access_token}"},
        params={
            "q": query,
            "type": "track",
            "limit": RESULTS_PER_QUERY,
        },
        timeout=30,
    )

    response.raise_for_status()
    return response.json()["tracks"]["items"]


def collect_spotify_candidates(access_token):
    tracks = {}

    for query in SEARCH_QUERIES:
        print(f"Spotify search: {query}")

        results = spotify_search(access_token, query)

        for track in results:
            if not track or not track.get("id"):
                continue

            tracks[track["id"]] = track

    return list(tracks.values())


def normalize_title(title):
    """
    Normalize titles enough to match Spotify titles against
    third-party stream tables while keeping the original title.
    """
    title = title.lower()

    # Remove a leading feature marker used by Kworb.
    title = re.sub(r"^\*\s*", "", title)

    # Normalize common punctuation.
    title = title.replace("’", "'")
    title = title.replace("–", "-")
    title = title.replace("—", "-")

    # Collapse whitespace.
    title = re.sub(r"\s+", " ", title).strip()

    return title


def clean_stream_value(value):
    """
    Convert values such as:
        1,234,567
        1.2B
        450M
    into integers where possible.
    """
    if pd.isna(value):
        return None

    text = str(value).strip().replace(",", "")

    if not text:
        return None

    # Plain integer.
    if text.isdigit():
        return int(text)

    match = re.match(
        r"^([0-9]+(?:\.[0-9]+)?)\s*([KMB])$",
        text.upper(),
    )

    if match:
        number = float(match.group(1))
        suffix = match.group(2)

        multiplier = {
            "K": 1_000,
            "M": 1_000_000,
            "B": 1_000_000_000,
        }[suffix]

        return int(number * multiplier)

    return None


def get_kworb_artist_tracks(artist_id):
    """
    Retrieve the public Kworb artist song table for a Spotify
    artist ID.

    Returns:
        dict normalized_title -> stream_count
    """
    url = KWORB_ARTIST_URL.format(artist_id=artist_id)

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/151 Safari/537.36"
        )
    }

    response = requests.get(
        url,
        headers=headers,
        timeout=30,
    )

    response.raise_for_status()

    tables = pd.read_html(response.text)

    if not tables:
        return {}

    # Find the table containing Song Title and Streams.
    for table in tables:
        columns = {
            str(column).strip().lower()
            for column in table.columns
        }

        if "song title" in columns and "streams" in columns:
            title_column = next(
                column
                for column in table.columns
                if str(column).strip().lower() == "song title"
            )

            streams_column = next(
                column
                for column in table.columns
                if str(column).strip().lower() == "streams"
            )

            result = {}

            for _, row in table.iterrows():
                title = str(row[title_column]).strip()
                streams = clean_stream_value(row[streams_column])

                if title and streams is not None:
                    result[normalize_title(title)] = streams

            return result

    return {}


def enrich_with_streams(tracks):
    """
    Group tracks by artist so we request each Kworb artist page
    only once.
    """
    artists = {}

    for track in tracks:
        for artist in track.get("artists", []):
            artist_id = artist.get("id")

            if artist_id:
                artists.setdefault(
                    artist_id,
                    artist.get("name", "Unknown Artist"),
                )

    print(
        f"\nUnique Spotify artists requiring stream lookup: "
        f"{len(artists)}"
    )

    stream_tables = {}

    for index, (artist_id, artist_name) in enumerate(
        artists.items(), start=1
    ):
        print(
            f"[{index}/{len(artists)}] "
            f"Getting stream data: {artist_name}"
        )

        try:
            stream_tables[artist_id] = get_kworb_artist_tracks(
                artist_id
            )
        except Exception as exc:
            print(f"    Could not retrieve stream data: {exc}")
            stream_tables[artist_id] = {}

        time.sleep(REQUEST_DELAY_SECONDS)

    enriched = []

    for track in tracks:
        artist_streams = []

        for artist in track.get("artists", []):
            artist_id = artist.get("id")
            artist_name = artist.get("name", "")

            if not artist_id:
                continue

            table = stream_tables.get(artist_id, {})
            title_key = normalize_title(track.get("name", ""))

            if title_key in table:
                artist_streams.append(
                    {
                        "artist": artist_name,
                        "streams": table[title_key],
                    }
                )

        # We need a conservative matching rule. If at least one
        # credited artist page contains the exact normalized title,
        # use the largest matching figure.
        stream_matches = [
            item["streams"]
            for item in artist_streams
            if item["streams"] is not None
        ]

        stream_count = max(stream_matches) if stream_matches else None

        enriched.append(
            {
                "track": track,
                "streams": stream_count,
                "stream_matches": artist_streams,
            }
        )

    return enriched


def save_results(enriched):
    rows = []

    for item in enriched:
        track = item["track"]
        artists = ", ".join(
            artist["name"]
            for artist in track.get("artists", [])
        )

        rows.append(
            {
                "Track": track.get("name"),
                "Artist": artists,
                "All-Time Spotify Streams": item["streams"],
                "Spotify Track ID": track.get("id"),
                "Spotify URI": track.get("uri"),
                "Spotify URL": track.get(
                    "external_urls", {}
                ).get("spotify"),
            }
        )

    df = pd.DataFrame(rows)

    df = df.sort_values(
        by="All-Time Spotify Streams",
        ascending=False,
        na_position="last",
    )

    df.to_excel(
        "spotify_edm_all_time_streams.xlsx",
        index=False,
    )

    return df


def main():
    print("=" * 70)
    print("             SPOTIFY EDM DISCOVERY ENGINE - V2")
    print("             ALL-TIME STREAM MODE")
    print("=" * 70)

    try:
        token = authorize()

        print("\nSpotify authorization successful.")
        print("Discovering EDM candidates...\n")

        tracks = collect_spotify_candidates(token)

        print(
            f"\nUnique Spotify candidate tracks found: "
            f"{len(tracks)}"
        )

        print("\nRetrieving external all-time stream data...")
        enriched = enrich_with_streams(tracks)

        matched = [
            item
            for item in enriched
            if item["streams"] is not None
        ]

        unmatched = len(enriched) - len(matched)

        matched.sort(
            key=lambda item: item["streams"],
            reverse=True,
        )

        print("\n" + "=" * 70)
        print("ALL-TIME MOST STREAMED EDM CANDIDATES")
        print("=" * 70)

        for rank, item in enumerate(
            matched[:TOP_N],
            start=1,
        ):
            track = item["track"]

            artists = ", ".join(
                artist["name"]
                for artist in track.get("artists", [])
            )

            print(
                f"{rank:02d}. {track['name']}\n"
                f"    Artist: {artists}\n"
                f"    Streams: {item['streams']:,}\n"
                f"    Spotify: "
                f"{track.get('external_urls', {}).get('spotify', '')}\n"
            )

        df = save_results(matched)

        # Save a JSON copy for later playlist integration.
        playlist_candidates = []

        for item in matched[:TOP_N]:
            track = item["track"]

            playlist_candidates.append(
                {
                    "name": track.get("name"),
                    "artists": [
                        artist.get("name")
                        for artist in track.get("artists", [])
                    ],
                    "streams": item["streams"],
                    "spotify_id": track.get("id"),
                    "spotify_uri": track.get("uri"),
                    "spotify_url": track.get(
                        "external_urls", {}
                    ).get("spotify"),
                }
            )

        with open(
            "spotify_edm_playlist_candidates.json",
            "w",
            encoding="utf-8",
        ) as file:
            json.dump(
                playlist_candidates,
                file,
                indent=2,
                ensure_ascii=False,
            )

        print("=" * 70)
        print(f"Spotify candidates:       {len(tracks)}")
        print(f"Matched to stream data:   {len(matched)}")
        print(f"Unmatched:                {unmatched}")
        print(f"Top tracks selected:      {min(TOP_N, len(matched))}")
        print("=" * 70)

        print("\nFiles created:")
        print("  spotify_edm_all_time_streams.xlsx")
        print("  spotify_edm_playlist_candidates.json")

        print(
            "\nNo Spotify playlist was changed. "
            "This version is discovery/ranking only."
        )

    except Exception as exc:
        print("\nERROR:", exc)

    input("\nPress Enter to close...")


if __name__ == "__main__":
    main()
