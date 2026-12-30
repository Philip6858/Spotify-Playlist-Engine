import re, time
from io import StringIO
import pandas as pd
import requests

# SPOTIFY EDM STREAM RANKING ENGINE - V3
# Uses a small pool of EDM-specific public datasets.
# No Spotify login and no playlist modification in this version.

SOURCE_PAGES = [
    ("EDM Greatest Hits", "https://chartmasters.org/album/various-artists/edm-greatest-hits/"),
    ("EDM Classics", "https://chartmasters.org/album/various-artists/edm-classics/"),
    ("EDM Hits", "https://chartmasters.org/album/various-artists/edm-hits/"),
    ("Best EDM of All Time", "https://chartmasters.org/album/various-artists/best-edm-of-all-time/"),
    ("EDM Speed Run", "https://chartmasters.org/album/various-artists/edm-speed-run/"),
    ("High Octane EDM", "https://chartmasters.org/album/various-artists/high-octane-edm/"),
    ("Hity EDM", "https://chartmasters.org/album/various-artists/hity-edm/"),
    ("The Very Best of EDM", "https://chartmasters.org/album/various-artists/the-very-best-of-edm/"),
]
TOP_N = 100
REQUEST_DELAY_SECONDS = 1.0
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/151 Safari/537.36"}

def normalize_title(title):
    title = str(title).strip().lower()
    title = title.replace("’", "'").replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", title).strip()

def parse_streams(value):
    if pd.isna(value): return None
    text = str(value).strip().replace(",", "")
    if text.isdigit(): return int(text)
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([KMB])", text.upper())
    if not m: return None
    return int(float(m.group(1)) * {"K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)])

def extract_verified_date(html):
    m = re.search(r"Streams last verified on\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})", html, re.I)
    return m.group(1) if m else ""

def get_song_table(html):
    tables = pd.read_html(StringIO(html))
    for table in tables:
        track_col = next((c for c in table.columns if str(c).strip().lower() == "track"), None)
        streams_col = next((c for c in table.columns if "spotify streams" in str(c).strip().lower()), None)
        if track_col is not None and streams_col is not None:
            return pd.DataFrame({
                "Track": table[track_col].astype(str),
                "Streams": table[streams_col].apply(parse_streams)
            })
    raise ValueError("Could not find the song-by-song Spotify stream table.")

def fetch_source(name, url):
    print(f"\nDownloading: {name}")
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    table = get_song_table(r.text).dropna(subset=["Streams"])
    table["Source"] = name
    table["Source URL"] = url
    table["Verified"] = extract_verified_date(r.text)
    table["Normalized Track"] = table["Track"].apply(normalize_title)
    print(f"  Retrieved {len(table)} tracks" + (f" | verified {table['Verified'].iloc[0]}" if table["Verified"].iloc[0] else ""))
    return table

def main():
    print("=" * 72)
    print("SPOTIFY EDM STREAM RANKING ENGINE - V3")
    print("EDM SOURCE POOL MODE")
    print("=" * 72)
    print("\nCollecting only EDM-specific source lists.")
    print("No Spotify login. No Spotify playlist changes.")
    frames = []
    for i, (name, url) in enumerate(SOURCE_PAGES):
        try:
            frames.append(fetch_source(name, url))
        except Exception as e:
            print(f"  FAILED: {e}")
        if i < len(SOURCE_PAGES)-1: time.sleep(REQUEST_DELAY_SECONDS)
    if not frames: raise RuntimeError("No EDM source pages could be retrieved.")
    raw = pd.concat(frames, ignore_index=True)
    ranking = (raw.groupby("Normalized Track", as_index=False)
        .agg(Track=("Track","first"), Reported_Streams=("Streams","max"),
             Source_Count=("Source","nunique"),
             Sources=("Source", lambda x: " | ".join(sorted(set(x)))),
             Verification_Dates=("Verified", lambda x: " | ".join(sorted({str(v) for v in x if str(v).strip()}))))
        .sort_values(["Reported_Streams","Source_Count"], ascending=[False,False])
        .reset_index(drop=True))
    ranking.insert(0, "Rank", range(1, len(ranking)+1))
    raw[["Track","Streams","Source","Source URL","Verified"]].to_excel("spotify_edm_source_data.xlsx", index=False)
    ranking.to_excel("spotify_edm_all_time_ranking.xlsx", index=False)
    print("\n" + "=" * 72)
    print(f"TOP {min(TOP_N,len(ranking))} EDM CANDIDATES")
    print("=" * 72)
    for _, row in ranking.head(TOP_N).iterrows():
        print(f"{int(row['Rank']):03d}. {row['Track']} — {int(row['Reported_Streams']):,} streams [{int(row['Source_Count'])} source(s)]")
    print("\nFiles created:")
    print("  spotify_edm_source_data.xlsx")
    print("  spotify_edm_all_time_ranking.xlsx")
    print("\nNext stage: match this ranked EDM pool to Spotify track IDs.")
    input("\nPress Enter to close...")

if __name__ == "__main__":
    main()
