import os

import requests

from spotify_edm_match_v4 import authorize, run_matching


PLAYLIST_ID = os.getenv("SPOTIFY_PLAYLIST_ID", "")
PLAYLIST_NAME = os.getenv("SPOTIFY_PLAYLIST_NAME", "EDM Stream Ranking")
PLAYLIST_DESCRIPTION = "Automatically updated from the Spotify EDM stream ranking."


def api_request(method, path, token, **kwargs):
    response = requests.request(
        method,
        "https://api.spotify.com/v1" + path,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
        **kwargs,
    )
    response.raise_for_status()
    return response


def create_playlist(token):
    profile = api_request("GET", "/me", token).json()
    response = api_request(
        "POST",
        "/me/playlists",
        token,
        json={
            "name": PLAYLIST_NAME,
            "public": False,
            "collaborative": False,
            "description": PLAYLIST_DESCRIPTION,
        },
    )
    print(f"Created playlist for {profile.get('display_name', 'Spotify user')}.")
    return response.json()["id"]


def replace_playlist_items(token, playlist_id, uris):
    existing = api_request(
        "GET", f"/playlists/{playlist_id}/items", token,
        params={"limit": 100, "fields": "items(item(uri)),next"},
    ).json()
    old_uris = [item["item"]["uri"] for item in existing.get("items", []) if item.get("item")]

    if old_uris:
        api_request(
            "DELETE", f"/playlists/{playlist_id}/items", token,
            json={"items": [{"uri": uri} for uri in old_uris]},
        )

    for start in range(0, len(uris), 100):
        api_request(
            "POST", f"/playlists/{playlist_id}/items", token,
            json={"uris": uris[start:start + 100]},
        )


def main():
    print("SPOTIFY EDM PLAYLIST ENGINE - V5")
    token = authorize([
        "user-read-private",
        "playlist-modify-private",
        "playlist-modify-public",
    ])
    matches = run_matching(access_token=token)
    matched = matches[matches["Match Status"] == "exact"]
    uris = list(dict.fromkeys(matched["Spotify URI"].dropna().tolist()))
    if not uris:
        raise RuntimeError("No exact Spotify matches were found; playlist was not changed.")

    playlist_id = PLAYLIST_ID or create_playlist(token)
    replace_playlist_items(token, playlist_id, uris)
    print(f"Updated playlist {playlist_id} with {len(uris)} exact matches.")


if __name__ == "__main__":
    main()