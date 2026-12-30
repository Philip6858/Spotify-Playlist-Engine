import re
import time
from io import StringIO

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ============================================================
# SPOTIFY EDM STREAM RANKING ENGINE - V3.1
#
# Goal:
#   Build a practical EDM candidate pool from EDM-specific
#   public datasets and rank tracks by reported all-time
#   Spotify streams.
#
# Important:
#   This is NOT a complete mathematical ranking of every EDM
#   track on Spotify. Spotify does not expose a public API
#   containing a complete all-time stream/genre database.
#
#   This version improves V3 by:
#     - using only verified EDM-specific ChartMasters pages
#     - retrying slow requests
#     - using a longer timeout
#     - continuing if one source is unavailable
#     - recording which sources contributed each track
#     - avoiding Spotify login entirely
# ============================================================

SOURCE_PAGES = [
    (
        "EDM Greatest Hits",
        "https://chartmasters.org/album/various-artists/edm-greatest-hits/",
    ),
    (
        "EDM Classics",
        "https://chartmasters.org/album/various-artists/edm-classics/",
    ),
    (
        "EDM Classics 2010 - 2015",
        "https://chartmasters.org/album/various-artists/edm-classics-2010/",
    ),
    (
        "EDM Hits",
        "https://chartmasters.org/album/various-artists/edm-hits/",
    ),
    (
        "Best EDM of All Time",
        "https://chartmasters.org/album/various-artists/best-edm-of-all-time/",
    ),
    (
        "EDM Speed Run",
        "https://chartmasters.org/album/various-artists/edm-speed-run/",
    ),
    (
        "High Octane EDM",
        "https://chartmasters.org/album/various-artists/high-octane-edm/",
    ),
    (
        "Hity EDM",
        "https://chartmasters.org/album/various-artists/hity-edm/",
    ),
    (
        "The Very Best of EDM",
        "https://chartmasters.org/album/various-artists/the-very-best-of-edm/",
    ),
]

TOP_N = 100
REQUEST_TIMEOUT = 90
RETRIES_PER_SOURCE = 3
RETRY_DELAY_SECONDS = 3

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/151.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def build_session():
    retry = Retry(
        total=2,
        connect=2,
        read=2,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )

    adapter = HTTPAdapter(max_retries=retry)

    session = requests.Session()
    session.headers.update(HEADERS)
    session.mount("https://", adapter)
    session.mount("http://", adapter)

    return session


def normalize_title(title):
    title = str(title).strip().lower()
    title = title.replace("’", "'")
    title = title.replace("–", "-")
    title = title.replace("—", "-")
    title = re.sub(r"\s+", " ", title)
    return title.strip()


def parse_streams(value):
    if pd.isna(value):
        return None

    text = str(value).strip().replace(",", "")

    if not text:
        return None

    if text.isdigit():
        return int(text)

    match = re.fullmatch(
        r"([0-9]+(?:\.[0-9]+)?)\s*([KMB])",
        text.upper(),
    )

    if not match:
        return None

    number = float(match.group(1))
    suffix = match.group(2)

    return int(
        number * {
            "K": 1_000,
            "M": 1_000_000,
            "B": 1_000_000_000,
        }[suffix]
    )


def extract_verified_date(html):
    patterns = [
        r"Streams last verified on\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})",
        r"streams last verified on\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})",
    ]

    for pattern in patterns:
        match = re.search(pattern, html, re.IGNORECASE)

        if match:
            return match.group(1)

    return ""


def get_song_table(html):
    tables = pd.read_html(StringIO(html))

    for table in tables:
        normalized = {
            str(column).strip().lower(): column
            for column in table.columns
        }

        track_col = normalized.get("track")

        streams_col = None

        for key, original in normalized.items():
            if "spotify streams" in key:
                streams_col = original
                break

        if track_col is None or streams_col is None:
            continue

        result = pd.DataFrame(
            {
                "Track": table[track_col].astype(str).str.strip(),
                "Streams": table[streams_col].apply(parse_streams),
            }
        )

        return result

    raise ValueError(
        "The page did not contain the expected Spotify stream table."
    )


def fetch_source(session, name, url):
    print(f"\nDownloading: {name}")

    last_error = None

    for attempt in range(1, RETRIES_PER_SOURCE + 1):
        try:
            print(
                f"  Attempt {attempt}/{RETRIES_PER_SOURCE}..."
            )

            response = session.get(
                url,
                timeout=REQUEST_TIMEOUT,
            )

            response.raise_for_status()

            verified = extract_verified_date(response.text)

            table = get_song_table(response.text)

            table = table.dropna(subset=["Streams"])
            table = table[
                table["Track"].str.strip() != ""
            ]

            table["Source"] = name
            table["Source URL"] = url
            table["Verified"] = verified
            table["Normalized Track"] = table["Track"].apply(
                normalize_title
            )

            print(
                f"  SUCCESS: {len(table)} tracks"
                + (
                    f" | verified {verified}"
                    if verified
                    else ""
                )
            )

            return table

        except Exception as exc:
            last_error = exc

            print(
                f"  Attempt {attempt} failed: {exc}"
            )

            if attempt < RETRIES_PER_SOURCE:
                time.sleep(RETRY_DELAY_SECONDS)

    print(
        f"  SOURCE SKIPPED after {RETRIES_PER_SOURCE} attempts."
    )

    return None


def build_ranking(raw):
    # Title-only normalization is deliberate here because the
    # ChartMasters compilation tables do not consistently expose
    # artist as a table column. Multiple source appearances give
    # us additional evidence for the candidate.
    grouped = (
        raw.groupby("Normalized Track", as_index=False)
        .agg(
            Track=("Track", "first"),
            Reported_Streams=("Streams", "max"),
            Source_Count=("Source", "nunique"),
            Sources=(
                "Source",
                lambda x: " | ".join(sorted(set(x))),
            ),
            Verification_Dates=(
                "Verified",
                lambda x: " | ".join(
                    sorted(
                        {
                            str(v)
                            for v in x
                            if str(v).strip()
                        }
                    )
                ),
            ),
        )
    )

    grouped = grouped.sort_values(
        by=["Reported_Streams", "Source_Count"],
        ascending=[False, False],
    ).reset_index(drop=True)

    grouped.insert(
        0,
        "Rank",
        range(1, len(grouped) + 1),
    )

    return grouped


def main():
    print("=" * 72)
    print("SPOTIFY EDM STREAM RANKING ENGINE - V3.1")
    print("EDM SOURCE POOL MODE")
    print("=" * 72)

    print(
        "\nThis version uses only EDM-specific source lists."
    )
    print(
        "It does NOT search Spotify and does NOT modify playlists."
    )
    print(
        "\nSlow sources will be retried instead of immediately"
        " being discarded."
    )

    session = build_session()

    frames = []

    for index, (name, url) in enumerate(
        SOURCE_PAGES,
        start=1,
    ):
        print(
            f"\nSOURCE {index}/{len(SOURCE_PAGES)}"
        )

        frame = fetch_source(
            session,
            name,
            url,
        )

        if frame is not None:
            frames.append(frame)

    if not frames:
        print(
            "\nNo source was successfully retrieved."
        )
        input("\nPress Enter to close...")
        return

    raw = pd.concat(
        frames,
        ignore_index=True,
    )

    ranking = build_ranking(raw)

    raw_output = raw[
        [
            "Track",
            "Streams",
            "Source",
            "Source URL",
            "Verified",
        ]
    ].copy()

    raw_output.to_excel(
        "spotify_edm_source_data_v3_1.xlsx",
        index=False,
    )

    ranking.to_excel(
        "spotify_edm_all_time_ranking_v3_1.xlsx",
        index=False,
    )

    top = ranking.head(TOP_N)

    print("\n" + "=" * 72)
    print("COLLECTION SUMMARY")
    print("=" * 72)

    print(
        f"Successful sources:     {len(frames)} / "
        f"{len(SOURCE_PAGES)}"
    )
    print(
        f"Raw source rows:        {len(raw):,}"
    )
    print(
        f"Unique EDM candidates:  {len(ranking):,}"
    )

    print("\n" + "=" * 72)
    print(
        f"TOP {min(TOP_N, len(top))} EDM CANDIDATES "
        "BY REPORTED ALL-TIME STREAMS"
    )
    print("=" * 72)

    for _, row in top.iterrows():
        print(
            f"{int(row['Rank']):03d}. "
            f"{row['Track']} — "
            f"{int(row['Reported_Streams']):,} streams "
            f"[{int(row['Source_Count'])} source(s)]"
        )

    print("\n" + "=" * 72)
    print("FILES CREATED")
    print("=" * 72)

    print("  spotify_edm_source_data_v3_1.xlsx")
    print("  spotify_edm_all_time_ranking_v3_1.xlsx")

    print(
        "\nThe ranking is a source-pool ranking, not a claim"
        " that it covers every EDM track on Spotify."
    )

    input("\nPress Enter to close...")


if __name__ == "__main__":
    main()
