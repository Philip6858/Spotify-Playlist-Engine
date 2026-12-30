import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import pandas as pd
import requests


CLIENT_ID = os.getenv(
    "SPOTIFY_CLIENT_ID",
    "e8a1c9a17cff46c6a58351747ff76ed7",
)
REDIRECT_URI = os.getenv("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")
PORT = int(urlparse(REDIRECT_URI).port or 8888)
RANKING_FILE = "spotify_edm_all_time_ranking_v3_1.xlsx"
OUTPUT_FILE = "spotify_edm_spotify_matches_v4.xlsx"
JSON_OUTPUT_FILE = "spotify_edm_spotify_matches_v4.json"
TOP_N = 100


class CallbackHandler(BaseHTTPRequestHandler):
    received_url = None

    def do_GET(self):
        CallbackHandler.received_url = self.path
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"<html><body style='font-family:Arial;text-align:center;padding:50px'>"
            b"<h2>Spotify authorization received.</h2>"
            b"<p>You can close this tab and return to Python.</p></body></html>"
        )

    def log_message(self, format, *args):
        pass


def normalize_title(value):
    value = str(value).lower().strip()
    value = re.sub(r"^\*\s*", "", value)
    value = value.replace("’", "'").replace("–", "-").replace("—", "-")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def make_code_verifier():
    return secrets.token_urlsafe(64)[:128]


def authorize(scopes):
    if not CLIENT_ID:
        raise RuntimeError("Set SPOTIFY_CLIENT_ID before running this script.")

    verifier = make_code_verifier()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(24)
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "state": state,
        "scope": " ".join(scopes),
    }

    CallbackHandler.received_url = None
    server = HTTPServer(("127.0.0.1", PORT), CallbackHandler)

    def listen():
        while CallbackHandler.received_url is None:
            server.handle_request()

    threading.Thread(target=listen, daemon=True).start()
    print("Opening Spotify authorization page...")
    webbrowser.open("https://accounts.spotify.com/authorize?" + urlencode(params))

    while CallbackHandler.received_url is None:
        time.sleep(0.2)
    server.server_close()

    query = parse_qs(urlparse(CallbackHandler.received_url).query)
    if query.get("state", [None])[0] != state:
        raise RuntimeError("Spotify authorization state mismatch.")
    if query.get("error", [None])[0]:
        raise RuntimeError("Spotify authorization failed: " + query["error"][0])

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


def spotify_search(access_token, title):
    response = requests.get(
        "https://api.spotify.com/v1/search",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"q": f'track:"{title}"', "type": "track", "limit": 10},
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("tracks", {}).get("items", [])


def match_candidate(access_token, source_title):
    candidates = spotify_search(access_token, source_title)
    source_key = normalize_title(source_title)
    ranked = []

    for track in candidates:
        spotify_title = track.get("name", "")
        spotify_key = normalize_title(spotify_title)
        if spotify_key == source_key:
            score = 100
            status = "exact"
        elif source_key in spotify_key or spotify_key in source_key:
            score = 80
            status = "partial"
        else:
            source_words = set(source_key.split())
            spotify_words = set(spotify_key.split())
            overlap = len(source_words & spotify_words) / max(len(source_words), 1)
            score = int(overlap * 70)
            status = "fuzzy"

        ranked.append((score, track, status))

    if not ranked:
        return None

    ranked.sort(key=lambda item: (item[0], item[1].get("popularity", 0)), reverse=True)
    score, track, status = ranked[0]
    if score < 80:
        return None

    artists = ", ".join(artist.get("name", "") for artist in track.get("artists", []))
    return {
        "Spotify Track ID": track.get("id", ""),
        "Spotify URI": track.get("uri", ""),
        "Spotify URL": track.get("external_urls", {}).get("spotify", ""),
        "Spotify Track": track.get("name", ""),
        "Spotify Artist": artists,
        "Spotify Popularity": track.get("popularity", 0),
        "Match Score": score,
        "Match Status": status,
    }


def match_ranking(access_token, ranking):
    rows = []
    for index, source_row in ranking.head(TOP_N).iterrows():
        title = source_row["Track"]
        print(f"Matching {index + 1}/{min(TOP_N, len(ranking))}: {title}")
        result = match_candidate(access_token, title)
        row = source_row.to_dict()
        row.update(result or {"Match Score": 0, "Match Status": "unmatched"})
        rows.append(row)
    return pd.DataFrame(rows)


def run_matching(access_token=None):
    ranking = pd.read_excel(RANKING_FILE)
    if "Track" not in ranking.columns or "Reported_Streams" not in ranking.columns:
        raise ValueError(f"{RANKING_FILE} is not a V3.1 ranking workbook.")

    token = access_token or authorize(["user-read-private"])
    matches = match_ranking(token, ranking)
    matches.to_excel(OUTPUT_FILE, index=False)
    matches.to_json(JSON_OUTPUT_FILE, orient="records", indent=2, force_ascii=False)
    print(f"Saved {OUTPUT_FILE} and {JSON_OUTPUT_FILE}")
    print(f"Matched: {(matches['Match Status'] != 'unmatched').sum()} / {len(matches)}")
    return matches


if __name__ == "__main__":
    run_matching()