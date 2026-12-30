import base64, hashlib, json, secrets, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlencode, urlparse, parse_qs
import requests

CLIENT_ID = "e8a1c9a17cff46c6a58351747ff76ed7"
REDIRECT_URI = "http://127.0.0.1:8888/callback"
PORT = 8888

SEARCH_QUERIES = [
    "genre:edm", "genre:electronic", "genre:dance", "genre:house",
    "genre:electro", "genre:trance", "genre:dubstep", "genre:techno"
]
RESULTS_PER_QUERY = 10
MIN_POPULARITY = 70
MAX_TRACKS_TO_DISPLAY = 50

class CallbackHandler(BaseHTTPRequestHandler):
    received_url = None
    def do_GET(self):
        CallbackHandler.received_url = self.path
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<html><body style='font-family:Arial;text-align:center;padding:50px'><h2>Spotify authorization received.</h2><p>You can close this tab and return to Python.</p></body></html>")
    def log_message(self, format, *args):
        pass

def code_verifier():
    return secrets.token_urlsafe(64)[:128]

def code_challenge(verifier):
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")

def authorize():
    if CLIENT_ID == "PASTE_YOUR_SPOTIFY_CLIENT_ID_HERE":
        raise RuntimeError("Replace CLIENT_ID with your Spotify Client ID from the Developer Dashboard.")

    verifier = code_verifier()
    state = secrets.token_urlsafe(24)
    params = {
        "client_id": CLIENT_ID, "response_type": "code",
        "redirect_uri": REDIRECT_URI, "code_challenge_method": "S256",
        "code_challenge": code_challenge(verifier), "state": state,
        "scope": "user-read-private"
    }
    auth_url = "https://accounts.spotify.com/authorize?" + urlencode(params)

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
        raise RuntimeError("Spotify authorization failed: " + query["error"][0])

    code = query.get("code", [None])[0]
    if not code:
        raise RuntimeError("No authorization code was returned.")

    r = requests.post("https://accounts.spotify.com/api/token", data={
        "client_id": CLIENT_ID, "grant_type": "authorization_code",
        "code": code, "redirect_uri": REDIRECT_URI,
        "code_verifier": verifier
    }, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]

def search(access_token, query):
    r = requests.get("https://api.spotify.com/v1/search",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"q": query, "type": "track", "limit": RESULTS_PER_QUERY},
        timeout=30)
    r.raise_for_status()
    return r.json()["tracks"]["items"]

def main():
    print("=" * 60)
    print("          SPOTIFY EDM DISCOVERY ENGINE - V1")
    print("=" * 60)

    try:
        token = authorize()
        print("\nAuthorization successful. Searching Spotify...\n")

        tracks = {}
        for query in SEARCH_QUERIES:
            print("Searching:", query)
            for track in search(token, query):
                if track and track.get("id"):
                    tracks[track["id"]] = track

        candidates = sorted(
            tracks.values(),
            key=lambda t: t.get("popularity", 0),
            reverse=True
        )
        qualifying = [t for t in candidates if t.get("popularity", 0) >= MIN_POPULARITY]

        print("\n" + "=" * 60)
        print("TOP EDM CANDIDATES")
        print("=" * 60)

        results = []
        for i, track in enumerate(qualifying[:MAX_TRACKS_TO_DISPLAY], 1):
            artists = ", ".join(a["name"] for a in track.get("artists", []))
            url = track.get("external_urls", {}).get("spotify", "")
            print(f"{i:02d}. {track['name']} — {artists} | Popularity: {track.get('popularity')}")

            results.append({
                "name": track["name"], "artists": artists,
                "popularity": track.get("popularity"),
                "spotify_id": track.get("id"), "spotify_uri": track.get("uri"),
                "spotify_url": url
            })

        with open("spotify_edm_candidates.json", "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, ensure_ascii=False)

        print("\nUnique candidates:", len(candidates))
        print("Popularity threshold:", MIN_POPULARITY)
        print("Qualifying tracks:", len(qualifying))
        print("Saved: spotify_edm_candidates.json")

    except Exception as e:
        print("\nERROR:", e)

    input("\nPress Enter to close...")

if __name__ == "__main__":
    main()
