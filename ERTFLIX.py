
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests


# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------

VIDEO_ID = "ERT_PS054625_E0"

API_BASE = "https://api.ertflix.opentv.com/"
LANGUAGE = "el_GR"

CACHE_DIR = Path(__file__).parent / ".cache"
TOKEN_FILE = CACHE_DIR / "ertflix_guest_token.json"

REQUEST_TIMEOUT = 30

TENANT_HEADERS = {
    "nv-tenant-id": "nagra",
    "tenantId": "nagra",
}

DEVICE_HEADERS = {
    "Nagra-Device-Type": "SmartTV",
    "Nagra-Target": "tv",
}

# ---------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

logger = logging.getLogger("ERTFLIX")


# ---------------------------------------------------------------------
# API Client
# ---------------------------------------------------------------------

class ERTFlixClient:

    def __init__(self) -> None:

        self.session = requests.Session()

        self.session.headers.update({
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json",
            "Accept-Language": LANGUAGE,
            "Origin": "https://www.ertflix.gr",
            "Referer": "https://www.ertflix.gr/",
            **TENANT_HEADERS,
            **DEVICE_HEADERS,
        })

        self.access_token: str | None = None

    def _url(self, path: str) -> str:
        return API_BASE + path.lstrip("/")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        payload: dict | None = None,
        authenticated: bool = True,
    ) -> dict[str, Any]:

        headers = {}

        if authenticated and self.access_token:
            headers["Authorization"] = (
                f"Bearer {self.access_token}"
            )

        url = self._url(path)

        logger.debug("API request: %s %s", method, url)

        response = self.session.request(
            method,
            url,
            params=params,
            json=payload,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )

        logger.info(
            "%s %s -> HTTP %d",
            method,
            path,
            response.status_code,
        )

        response.raise_for_status()

        data = response.json()

        if not isinstance(data, dict):
            raise RuntimeError(
                f"Unexpected API response: {type(data).__name__}"
            )

        return data

    # -----------------------------------------------------------------
    # Guest authentication
    # -----------------------------------------------------------------

    def authenticate(self) -> None:

        CACHE_DIR.mkdir(parents=True, exist_ok=True)

        # Reuse an unexpired cached guest token.
        try:
            cached = json.loads(
                TOKEN_FILE.read_text(encoding="utf-8")
            )

            if (
                cached.get("token")
                and time.time() < cached.get("expiry", 0) - 600
            ):
                self.access_token = cached["token"]
                logger.info("Using cached guest token.")
                return

        except (OSError, ValueError, TypeError):
            logger.info("No usable cached token.")

        logger.info("Requesting anonymous access token.")

        data = self._request(
            "POST",
            "ias/v2/anonymoustoken",
            payload={},
            authenticated=False,
        )

        token = data.get("access_token")

        if not token:
            raise RuntimeError(
                "Anonymous authentication returned no access token."
            )

        expiry = time.time() + int(
            data.get("expires_in", 3888000)
        )

        self.access_token = token

        TOKEN_FILE.write_text(
            json.dumps({
                "token": token,
                "expiry": expiry,
            }),
            encoding="utf-8",
        )

        logger.info("Guest authentication successful.")

    # -----------------------------------------------------------------
    # Programme metadata
    # -----------------------------------------------------------------

    def get_mediacard(self, video_id: str) -> dict:

        logger.info("Retrieving mediacard: %s", video_id)

        return self._request(
            "GET",
            f"metadata/v1/vod/{video_id}/mediacard",
            params={
                "deviceType": "SmartTV",
                "lang": LANGUAGE,
            },
        )

    # -----------------------------------------------------------------
    # Series / seasons
    # -----------------------------------------------------------------

    def get_seasons(self, series_ref: str) -> list[dict]:

        logger.info("Retrieving seasons: %s", series_ref)

        data = self._request(
            "GET",
            "metadata/delivery/ERT/vod/series",
            params={
                "filter": json.dumps({
                    "seriesRef": series_ref,
                    "locale": LANGUAGE,
                }, separators=(",", ":")),
                "sort": '[["SeasonNumberNumeric",1]]',
                "offset": 0,
                "limit": 300,
            },
        )

        return data.get("series", [])

    def get_episodes(self, season_ref: str) -> list[dict]:

        logger.info("Retrieving episodes: %s", season_ref)

        data = self._request(
            "GET",
            "metadata/delivery/v2/ERT/vod/editorials",
            params={
                "filter": json.dumps({
                    "editorial.seasonRef": season_ref,
                    "locale": LANGUAGE,
                }, separators=(",", ":")),
                "sort": '[["editorial.episodeNumber",1]]',
                "offset": 0,
                "limit": 300,
            },
        )

        return data.get("editorials", [])

    # -----------------------------------------------------------------
    # Stream identification
    # -----------------------------------------------------------------

    @staticmethod
    def get_stream(episode: dict) -> tuple[str | None, str | None]:

        # Prefer the SmartTV AV playlist.
        for technical in episode.get("technicals") or []:

            if "SmartTV" not in (
                technical.get("deviceType") or []
            ):
                continue

            media = technical.get("media") or {}

            playlist = media.get("AV_PlaylistName") or {}

            if playlist.get("uri"):
                return (
                    playlist["uri"],
                    playlist.get("drmId"),
                )

        # Fall back to the generic media field.
        media = episode.get("media")

        if isinstance(media, list) and media:
            return (
                media[0].get("uri"),
                media[0].get("drmId"),
            )

        if isinstance(media, dict):
            return (
                media.get("uri"),
                media.get("drmId"),
            )

        return None, None

    # -----------------------------------------------------------------
    # Playback URL / DRM authorization
    # -----------------------------------------------------------------

    def resolve_stream(
        self,
        stream_url: str,
        drm_id: str | None,
    ) -> dict:

        if not drm_id:
            return {
                "playback_url": stream_url,
                "content_token": None,
            }

        logger.info("Resolving DRM playback authorization.")

        data = self._request(
            "GET",
            "urlbuilder/v1/playout/content/token",
            params={
                "content_id": drm_id,
                "type": "account",
                "content_URL": stream_url,
            },
        )

        auth = data.get("contentAuthToken") or {}

        return {
            "playback_url": (
                data.get("playbackUrl")
                or data.get("cdnAccessToken")
                or stream_url
            ),
            "content_token": auth.get("content_token"),
        }


# ---------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------

def safe_manifest_url(url: str) -> str:

    """Remove potentially sensitive query parameters."""

    parsed = urlparse(url)

    return (
        f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    )


def main() -> None:

    client = ERTFlixClient()

    try:

        # Step 1: Authenticate.
        client.authenticate()

        # Step 2: Retrieve the original item.
        card = client.get_mediacard(VIDEO_ID)

        # Some responses wrap the actual metadata in data.
        if isinstance(card.get("data"), dict):
            card = card["data"]

        logger.info("Programme: %s", card.get("Title"))
        logger.info("Description: %s", card.get("Description"))

        # Step 3: Determine whether this is a series.
        series_ref = card.get("MasterSeries")

        if not series_ref and VIDEO_ID.endswith("_E0"):
            series_ref = VIDEO_ID[:-3]

        if series_ref:

            logger.info("Series reference: %s", series_ref)

            seasons = client.get_seasons(series_ref)

            logger.info("Seasons found: %d", len(seasons))

            for season in seasons:

                season_ref = season.get("id")

                if not season_ref:
                    continue

                logger.info(
                    "Season: %s | %s",
                    season.get("SeasonNumber"),
                    season.get("Title"),
                )

                episodes = client.get_episodes(season_ref)

                logger.info("Episodes found: %d", len(episodes))

                for episode in episodes:

                    stream_url, drm_id = client.get_stream(episode)

                    logger.info(
                        "Episode: %s | %s",
                        episode.get("EpisodeNumber"),
                        episode.get("Title"),
                    )

                    if stream_url:
                        logger.info(
                            "Stream: %s",
                            safe_manifest_url(stream_url),
                        )

                    if drm_id:
                        logger.info("DRM ID available.")

            return

        # Step 4: Standalone VOD.
        stream_url, drm_id = client.get_stream(card)

        if not stream_url:
            logger.warning(
                "No stream found in mediacard. Inspect metadata."
            )
            return

        playback = client.resolve_stream(
            stream_url,
            drm_id,
        )

        logger.info(
            "Playback URL: %s",
            safe_manifest_url(playback["playback_url"]),
        )

        logger.info(
            "Content authorization token: %s",
            "Available" if playback["content_token"] else "Not required",
        )

    except requests.RequestException:
        logger.exception("ERTFLIX HTTP/API request failed.")

    except Exception:
        logger.exception("ERTFLIX extraction failed.")


if __name__ == "__main__":
    main()
