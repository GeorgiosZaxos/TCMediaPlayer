"""Video/audio player widget: Qt Multimedia (FFmpeg backend) + controls, playlist and shortcuts."""

from __future__ import annotations

import bisect
import glob
import hashlib
import html
import json
import logging
import random
import re
import shutil
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
import urllib.request
from urllib.parse import urlencode, urljoin

import mutagen
from mutagen.id3 import USLT
from PyQt6.QtCore import QEvent, QObject, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl, QUrlQuery, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QDesktopServices, QImage, QKeyEvent, QPixmap
from PyQt6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QSlider,
    QPlainTextEdit,
    QSplitter,
    QStyle,
    QTextBrowser,
    QTextEdit,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from tc_media_player import identify, log as logfile
from tc_media_player import APP_NAME, MEDIA_EXTENSIONS, PLAYLIST_EXTENSIONS, VIDEO_EXTENSIONS
from tc_media_player.epg import GuideWindow, m3u_epg_urls
from tc_media_player.icons import icon
from tc_media_player.win32_embed import embed_widget_into_hwnd, is_valid_hwnd, notify_parent_close, sync_embedded_geometry

SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0, 4.0)
LOOP_MODES = ("Loop: off", "Loop: one", "Loop: all")
# The song page is a stage: the line being sung is lit, lines to come wait in half light, sung lines fade.
STAGE, LIT, AHEAD, SUNG, NOW, ERROR = "#1B1622", "#EEE7F3", "#9A8FA6", "#5E5468", "#F2B640", "#FF7A6B"
ASPECT_MODES = (
    Qt.AspectRatioMode.KeepAspectRatio,
    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
    Qt.AspectRatioMode.IgnoreAspectRatio,
)
RESUME_MIN_MS = 10_000
LYRICS_API = "https://lrclib.net/api/search"
GREEK_LYRICS = "https://stixoi.info"  # LRCLIB has almost no Greek songs
FREE_TV = "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8"  # every country, as group-title
NEXUS = "https://dearbulut.github.io/iptv/playlists"  # health-checked twice a day; country lists carry a TV guide
NEXUS_COUNTRIES = {
    "us": "USA", "uk": "United Kingdom", "ie": "Ireland", "de": "Germany", "at": "Austria", "ch": "Switzerland",
    "fr": "France", "be": "Belgium", "nl": "Netherlands", "it": "Italy", "es": "Spain", "pt": "Portugal",
    "pl": "Poland", "se": "Sweden",
}
# Pluto TV / Samsung TV Plus per country, each list pointing at its own guide; streams go through the jmp2.uk relay
FAST = "https://raw.githubusercontent.com/BuddyChewChew/app-m3u-generator/main/playlists"
FAST_COUNTRIES = {"de": "Germany", "gb": "United Kingdom", "fr": "France", "it": "Italy", "es": "Spain", "us": "USA"}
# Written to live_tv.json on first use; the user edits that file to add, remove or reorder sources.
LIVE_TV_DEFAULTS = [
    {"name": "Free-TV: free channels of every country (type one in the filter)", "url": FREE_TV},
    {"name": "IPTV Nexus: all working channels, with TV guide", "url": f"{NEXUS}/online.m3u"},
    {"name": "iptv-org: Europe, with TV guide", "url": "https://iptv-org.github.io/iptv/regions/eur.m3u"},
    {"name": "iptv-org: North America, with TV guide", "url": "https://iptv-org.github.io/iptv/regions/nam.m3u"},
    {"name": "IPTV Nexus: Greek-language (Greece, Cyprus, ...)", "url": f"{NEXUS}/language/ell.m3u"},
    *({"name": f"IPTV Nexus: {name}", "url": f"{NEXUS}/country/{code}.m3u"} for code, name in NEXUS_COUNTRIES.items()),
    *({"name": f"{service}: {name}, with TV guide", "url": f"{FAST}/{prefix}_{code}.m3u"}
      for service, prefix in (("Pluto TV", "plutotv"), ("Samsung TV Plus", "samsungtvplus"))
      for code, name in FAST_COUNTRIES.items()),
    {"name": "free-us-tv: Pluto, Samsung, Plex, Roku (US, with TV guide)",
     "url": "https://raw.githubusercontent.com/Smore10/free-us-tv/main/playlist.m3u"},
    {"name": "greek-iptv (skarveem): Greece, with TV guide",
     "url": "https://raw.githubusercontent.com/skarveem/greek-iptv/main/greek_tv.m3u", "epg": "https://ext.greektv.app/epg/epg.xml.gz"},
    {"name": "greek-iptv-list (xbaladis): Greek channels, extensive",
     "url": "https://raw.githubusercontent.com/xbaladis/greek-iptv-list/main/greek_channels.m3u"},
    {"name": "Greek-iptv-list (sainiok): Greek sports",
     "url": "https://raw.githubusercontent.com/sainiok/Greek-iptv-list/main/Greek%20iptv%20m3u"},
    {"name": "iptv-playlist (daedalus317): English TV, with TV guide",
     "url": "https://raw.githubusercontent.com/daedalus317/iptv-playlist/main/channels.m3u",
     "epg": "https://raw.githubusercontent.com/daedalus317/iptv-playlist/main/epg.xml.gz"},
    {"name": "free-iptv (bstillitano): Australia, UK, US, Malta, with TV guide",
     "url": "https://raw.githubusercontent.com/bstillitano/free-iptv/main/playlists/free-tv.m3u"},
    {"name": "IPTV-Scraper-Zilla: Xumo, with TV guide", "url": "https://raw.githubusercontent.com/abusaeeidx/IPTV-Scraper-Zilla/main/xumo_playlist.m3u"},
    {"name": "IPTV-Scraper-Zilla: Roku", "url": "https://raw.githubusercontent.com/abusaeeidx/IPTV-Scraper-Zilla/main/Roku-All.m3u"},
]
GREEK = re.compile("[Ͱ-Ͽἀ-῿]")
log = logging.getLogger(__name__)
LRC_TAG = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
SUB_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d+)")
SUB_EXTENSIONS = ("srt", "ass", "ssa")
LRC_META = re.compile(r"^\[[a-zA-Z]+:.*\]$")  # [ar:Artist], [offset:..] header lines
URL_RE = re.compile(r"^[a-z][a-z0-9+.-]+://", re.IGNORECASE)  # http, https, rtsp, udp...; never C:\
EXTINF_ATTR = re.compile(r'\s([\w-]+)="([^"]*)"')
# Files that belong to a video/song and go with it on delete ("Movie.en.srt", "Song.lrc", ...).
SIDECAR_SUFFIXES = {".srt", ".vtt", ".ass", ".ssa", ".ttml", ".nfo", ".jpg", ".png", ".webp", ".json", ".m3u", ".lrc", ".txt"}
TEXT_INPUTS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)


def format_time(ms: int) -> str:
    seconds = max(0, ms) // 1000
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def folder_playlist(path: Path) -> list[Path]:
    """All media files in folder `path`, or next to file `path` (itself always included), sorted by name."""
    folder = path if path.is_dir() else path.parent
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix[1:].lower() in MEDIA_EXTENSIONS]
    if not path.is_dir() and path not in files:
        files.append(path)
    return sorted(files, key=lambda p: p.name.lower())


def subtitle_files(path: Path) -> list[Path]:
    """Subtitle sidecars of `path`: "Movie.srt" first, then variants like "Movie.en.srt"."""
    return sorted(
        (p for ext in SUB_EXTENSIONS for p in path.parent.glob(f"{glob.escape(path.stem)}*.{ext}")),
        key=lambda p: (p.stem != path.stem, p.name.lower()),
    )


def missing_extras(files: list[Path]) -> tuple[list[Path], list[Path]]:
    """(videos without subtitle files, songs without .lrc/.txt or tag lyrics)."""
    videos = [p for p in files if p.suffix[1:].lower() in VIDEO_EXTENSIONS]
    songs = [p for p in files if p not in videos]
    return (
        [p for p in videos if not subtitle_files(p)],
        [p for p in songs if not (p.with_suffix(".lrc").is_file() or p.with_suffix(".txt").is_file() or tag_lyrics(p))],
    )


def fetch_best_subtitles(path: Path, langs: str) -> list[Path]:
    """Download the best subtitle per language for a video; returns the saved files."""
    import subliminal  # heavy import, only when asked
    from babelfish import Language

    if not subliminal.region.is_configured:
        subliminal.region.configure("dogpile.cache.memory", replace_existing_backend=True)
    video = subliminal.refine(subliminal.scan_video(str(path)), refiners=("hash",))
    languages = {Language.fromietf(code.strip()) for code in langs.split(",") if code.strip()}
    saved = []
    for sub in subliminal.download_best_subtitles({video}, languages).get(video, []):
        if sub.content and sub.is_valid():
            target = unused_path(Path(sub.get_path(video)))
            target.write_text(sub.text, encoding="utf-8")
            saved.append(target)
    return saved


def fetch_best_lyrics(path: Path) -> list[Path]:
    """Best LRCLIB lyrics for a song, saved as its .lrc (the song file is not touched); [] if none."""
    try:
        audio = mutagen.File(path, easy=True)
    except Exception:  # damaged/unknown file: the name still says what the song is
        audio = None
    tags =getattr(audio, "tags", None) or {}
    title, artist = (tags.get("title") or [""])[0], (tags.get("artist") or [""])[0]
    if not title:  # "Artist - Title.mp3"
        artist, _, title = path.stem.rpartition(" - ")
    query = {"track_name": title.strip()} | ({"artist_name": artist.strip()} if artist.strip() else {})
    request = urllib.request.Request(f"{LYRICS_API}?{urlencode(query)}", headers={"User-Agent": APP_NAME})
    with urllib.request.urlopen(request, timeout=15) as reply:
        results = json.loads(reply.read())
    text = pick_lyrics(results, getattr(getattr(audio, "info", None), "length", 0) or 0)
    if not text:
        return []
    lrc = path.with_suffix(".lrc")
    with lrc.open("x", encoding="utf-8") as fh:  # "x": never overwrite a file that appeared meanwhile
        fh.write(text)
    return [lrc]


def unused_path(path: Path) -> Path:
    """`Movie.en.srt`, else `Movie.en.2.srt`, ...: a download never overwrites the user's subtitle file."""
    base, n = path, 1
    while path.exists():
        n += 1
        path = base.with_name(f"{base.stem}.{n}{base.suffix}")
    return path


def live_tv_sources(path: Path) -> list[tuple[str, str, str]]:
    """`(name, url, epg)` of each Live TV source in the user's JSON file, which is created with the defaults if missing.

    `epg`, optional, is a TV guide URL used instead of the one the playlist names.

    Entries without a text name and url are skipped; raises OSError or ValueError if the file cannot be read."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(LIVE_TV_DEFAULTS, indent=2, ensure_ascii=False), encoding="utf-8")
    data = json.loads(path.read_text(encoding="utf-8-sig"))  # -sig: Notepad may add a BOM
    return [
        (s["name"].strip(), s["url"].strip(), s["epg"].strip() if isinstance(s.get("epg"), str) else "")
        for s in (data if isinstance(data, list) else [])
        if isinstance(s, dict) and isinstance(s.get("name"), str) and isinstance(s.get("url"), str) and s["url"].strip()
    ]


def read_text(path: Path) -> str:
    return decode_text(path.read_bytes())


def decode_text(data: bytes) -> str:
    """Sidecar and playlist text: UTF-8 if valid, else a detected legacy codepage (Greek cp1253, ...), else cp1252."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    import chardet  # comes with subliminal

    guess = chardet.detect(data[:65536])
    # Non-Latin codepages score 0.15+, while short Latin text gets wild guesses (French as Arabic) below 0.05.
    encoding = guess["encoding"] if guess["confidence"] >= 0.1 else "cp1252"
    try:
        return data.decode(encoding or "cp1252", errors="replace")
    except LookupError:  # a codepage name Python does not know
        return data.decode("cp1252", errors="replace")


def parse_m3u(text: str, base: Path | str) -> list[tuple[Path | str, str, dict[str, str]]]:
    """(Extended) M3U entries as `(location, name, attributes)`, e.g. attributes `group-title`, `tvg-id`.

    Relative entries resolve against `base` (a folder or URL); URLs stay `str`, local entries become `Path`."""
    entries, name, attrs = [], "", {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            attrs = dict(EXTINF_ATTR.findall(line))
            name = EXTINF_ATTR.sub("", line).partition(",")[2].strip()  # attributes first: values may hold commas
        elif line and not line.startswith("#"):
            if line.lower().startswith("file:"):
                location = Path(QUrl(line).toLocalFile())
            elif URL_RE.match(line):
                location = line
            else:
                location = urljoin(base, line) if isinstance(base, str) else base / line
            entries.append((location, name or (location.name if isinstance(location, Path) else location), attrs))
            name, attrs = "", {}
    return entries


def _ms(h: str, m: str, s: str, frac: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(frac.ljust(3, "0")[:3])


def parse_subtitles(text: str) -> list[tuple[int, int, str]]:
    """SRT blocks or ASS/SSA Dialogue lines as sorted `(start_ms, end_ms, text)`; styling stripped."""
    cues = []
    if "[Events]" in text:
        for line in text.splitlines():
            fields = line.split(",", 9)
            times = [SUB_TIME.match(f.strip()) for f in fields[1:3]]
            if line.startswith("Dialogue:") and len(fields) == 10 and all(times):
                body = re.sub(r"\{[^}]*\}", "", fields[9]).replace("\\N", "\n").replace("\\n", "\n")
                cues.append((_ms(*times[0].groups()), _ms(*times[1].groups()), body.strip()))
    else:
        for block in re.split(r"\n\s*\n", text.replace("\r", "")):
            lines = block.strip().splitlines()
            arrow = next((i for i, line in enumerate(lines) if "-->" in line), None)
            times = SUB_TIME.findall(lines[arrow]) if arrow is not None else []
            if len(times) >= 2:
                body = re.sub(r"<[^>]+>", "", "\n".join(lines[arrow + 1 :]))
                cues.append((_ms(*times[0]), _ms(*times[1]), body.strip()))
    return sorted(cues)


def tag_lyrics(path: Path) -> str:
    """Lyrics stored in the file's own tags (ID3 SYLT/USLT, Vorbis/APE LYRICS, MP4 \u00a9lyr, WMA), or ""."""
    try:
        tags = getattr(mutagen.File(path), "tags", None)
    except Exception:  # mutagen raises many error types on damaged or unknown files
        return ""
    if not tags:
        return ""
    if hasattr(tags, "getall"):  # ID3: synced (milliseconds) first, then plain
        for frame in tags.getall("SYLT"):
            if frame.format == 2 and frame.text:
                return "\n".join(f"[{ms // 60000:02d}:{ms % 60000 / 1000:05.2f}]{text}" for text, ms in frame.text)
        return next((frame.text for frame in tags.getall("USLT") if frame.text.strip()), "")
    for key in ("LYRICS", "UNSYNCEDLYRICS", "UNSYNCED LYRICS", "\u00a9lyr", "WM/Lyrics"):
        try:
            value = tags.get(key)
        except (KeyError, ValueError):
            continue
        text = str(value[0] if isinstance(value, list) and value else value or "")
        if text.strip():
            return text
    return ""


def save_tag_lyrics(path: Path, text: str, overwrite: bool = False) -> bool:
    """Store lyrics in the file's own tags; unless `overwrite`, only timed lyrics replace existing, untimed ones.

    Raises on unsupported/unwritable files."""
    old = tag_lyrics(path)
    if old and not overwrite and (LRC_TAG.search(old) or not LRC_TAG.search(text)):
        return False
    audio = mutagen.File(path)
    if audio is None:
        raise ValueError("unsupported tag format")
    had_tags = audio.tags is not None
    if not had_tags:
        audio.add_tags()
    tags = audio.tags
    if hasattr(tags, "getall"):  # ID3: LRC text in USLT keeps the timing for players (and us) that read it
        if overwrite:
            tags.delall("SYLT")  # tag_lyrics reads it before USLT
        frame = next((f for f in tags.getall("USLT") if f.text.strip()), None)
        if frame:  # the one tag_lyrics reads; other languages stay
            frame.encoding, frame.text = 3, text
        else:
            tags.add(USLT(encoding=3, lang="eng", desc="", text=text))
        # Keep an existing v2.4 tag; otherwise v2.3, the version Windows Explorer reads.
        audio.save(v2_version=4 if had_tags and tags.version >= (2, 4, 0) else 3)
        return True
    key = {"MP4Tags": "\u00a9lyr", "ASFTags": "WM/Lyrics", "APEv2": "Lyrics"}.get(type(tags).__name__, "LYRICS")
    tags[key] = text
    audio.save()
    return True


def to_lrc(times: list[int], lines: list[str]) -> str:
    return "\n".join(f"[{ms // 60000:02d}:{ms % 60000 / 1000:06.3f}]{text}" for ms, text in zip(times, lines))


def parse_lyrics(text: str) -> list[tuple[int, str]]:
    """LRC as sorted `(ms, line)`; text without timestamps as `(-1, line)` rows."""
    synced, plain = [], []
    for line in text.splitlines():
        tags = LRC_TAG.findall(line)
        if tags:
            body = LRC_TAG.sub("", line).strip()
            synced += [(int(m) * 60_000 + round(float(s) * 1000), body) for m, s in tags]
        elif not LRC_META.match(line.strip()):
            plain.append(line.rstrip())
    return sorted(synced) if synced else [(-1, line) for line in plain]


def pick_lyrics(results: object, duration_s: float) -> str:
    """Best LRCLIB search hit (untrusted JSON): closest duration, synced before plain."""
    if not isinstance(results, list):
        return ""
    hits = [r for r in results if isinstance(r, dict)]
    hits.sort(key=lambda r: abs(r["duration"] - duration_s) if isinstance(r.get("duration"), (int, float)) else 1e9)
    for key in ("syncedLyrics", "plainLyrics"):
        for hit in hits:
            if isinstance(hit.get(key), str) and hit[key].strip():
                return hit[key]
    return ""


def pick_timed_lyrics(results: object, duration_s: float, plain: str) -> str:
    """Timed LRCLIB version (untrusted JSON) of the `plain` lyrics: same length and mostly the same words, else ""."""
    def words(text: str) -> set[str]:
        return {title_key(w) for w in text.split()} - {""}

    have = words(plain)
    for hit in results if isinstance(results, list) else []:
        if not isinstance(hit, dict) or not isinstance(hit.get("duration"), (int, float)) or abs(hit["duration"] - duration_s) > 3:
            continue
        text = hit.get("syncedLyrics")
        if isinstance(text, str) and LRC_TAG.search(text):
            found = words(LRC_TAG.sub(" ", text))
            if have and len(have & found) >= 0.6 * max(len(have), len(found)):
                return text
    return ""


def html_text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def title_key(text: str) -> str:
    """Compare titles without accents, case or punctuation: "Αν μ΄ αγαπάς" matches "ΑΝ Μ' ΑΓΑΠΑΣ"."""
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return re.sub(r"\W", "", plain.casefold())


def parse_stixoi_search(page: str) -> list[tuple[str, str, str]]:
    """`(song path, title, credits)` hits of a stixoi.info search page (untrusted HTML)."""
    hits = []
    for href, body in re.findall(r'<a[^>]+href="(/songs/\d+)"[^>]*>(.*?)</a>', page, re.S):
        title = re.search(r'class="font-medium">(.*?)</span>(.*)', body, re.S)
        if title:
            hits.append((href, html_text(title.group(1)), html_text(title.group(2)).strip("· ")))
    return hits


def parse_stixoi_song(page: str) -> str:
    """Lyrics of a stixoi.info song page: one span per line, stanza breaks as blank spans."""
    section = page[page.find('id="lyrics"') :]
    section = section[: section.find("</article>")]
    lines = re.findall(r'<span class="[^"]*whitespace-pre-wrap[^"]*">(.*?)</span>', section, re.S)
    return "\n".join(html_text(line) for line in lines).strip()


class SeekSlider(QSlider):
    """Slider that jumps straight to the clicked position."""

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            value = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), int(event.position().x()), self.width()
            )
            self.setValue(value)
            self.sliderMoved.emit(value)
        super().mousePressEvent(event)


class PlayerWindow(QWidget):
    _bg_done = pyqtSignal(object, object)  # (callback, result) from a worker thread back to the GUI thread

    def __init__(self, parent_hwnd: int = 0) -> None:
        super().__init__()
        self.parent_hwnd = parent_hwnd
        self._bg_done.connect(lambda done, result: done(result))
        self.settings = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, APP_NAME, APP_NAME)
        self.current: Path | str | None = None  # str: a URL
        self.title = ""
        self._error = ""  # playback failure, shown on the media area until the next entry
        self._loading = False  # a stream is connecting: "Loading <channel>" stays up until it loads
        self._identifying = False
        self._syncing: set[Path] = set()  # songs Whisper is timing the lyrics of
        self._identified: tuple[Path, Path, dict[str, list[str]]] | None = None  # (new path, old path, old tags)
        self.playlist: list[Path | str] = []
        self._list_reply: QNetworkReply | None = None
        self.epg_urls: list[str] = []  # XMLTV guide files named by the open M3U list
        self.guide: GuideWindow | None = None
        self.loop_mode = 0
        self.aspect_index = 0
        self._pending_resume = 0
        self.lyrics: list[tuple[int, str]] = []
        self.subs: list[tuple[int, int, str]] = []  # cues of sub_file
        self.sub_files: list[Path] = []  # external subtitle files of the current video
        self.sub_file: Path | None = None  # the external file shown, None for an embedded track or off
        self.sub_delay = 0  # ms, positive shows subtitles later; per file
        self._sub_text: str | None = None
        self._lyric_index: int | None = None
        self._taps: list[int] | None = None  # tap-to-sync in progress: start (ms) of each line so far
        self.net = QNetworkAccessManager(self)

        self.setWindowTitle(APP_NAME)
        self.setAcceptDrops(True)
        self.setStyleSheet(
            f"#artPage, QLabel#art, QTextBrowser#lyrics {{ background: {STAGE}; color: {LIT}; border: none; }}"
            " QTextBrowser#lyrics { font-size: 13pt; }"
            " #videoBox { background: black; }"
            # The played part of the seek and volume bars is lit like the line being sung.
            " QSlider::groove:horizontal { height: 4px; background: palette(mid); border-radius: 2px; }"
            f" QSlider::sub-page:horizontal {{ background: {NOW}; border-radius: 2px; }}"
            f" QSlider::handle:horizontal {{ width: 12px; margin: -4px 0; border-radius: 6px; background: {NOW}; }}"
        )

        self.audio = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        # Zoom makes the video bigger than this box, which clips it; this box is what goes fullscreen.
        self.video_box = QWidget(objectName="videoBox")
        self.video_box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.video = QVideoWidget(self.video_box)
        self.zoom = 1.0
        self.player.setVideoOutput(self.video)
        self.video.videoSink().videoSizeChanged.connect(self._place_video)

        self.art = QLabel(alignment=Qt.AlignmentFlag.AlignCenter, objectName="art")
        self.art.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.lyrics_view = QTextBrowser(objectName="lyrics", focusPolicy=Qt.FocusPolicy.NoFocus, visible=False)
        self.lyrics_view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        # Audio view: cover/title above lyrics; this page goes fullscreen for audio files.
        self.art_page = QWidget(objectName="artPage", visible=False)
        self.art_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        page = QVBoxLayout(self.art_page)
        page.addWidget(self.art, 1)
        page.addWidget(self.lyrics_view, 2)
        # A box layout (not QStackedLayout) because it skips children that became fullscreen windows;
        # QStackedLayout kept resizing them, which dropped fullscreen.
        media = QWidget()
        box = QVBoxLayout(media)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.video_box)
        box.addWidget(self.art_page)

        self.playlist_view = QListWidget()
        self.playlist_view.itemActivated.connect(lambda item: self._play(self.playlist[self.playlist_view.row(item)]))
        self.filter = QLineEdit(placeholderText="Filter by name or group", clearButtonEnabled=True)
        self.filter.textChanged.connect(self._apply_filter)
        self.playlist_panel = QWidget(visible=bool(self.settings.value("playlist_visible", False, bool)))
        panel = QVBoxLayout(self.playlist_panel)
        panel.setContentsMargins(0, 0, 0, 0)
        panel.addWidget(self.filter)
        self.auto_fetch = QCheckBox("Fetch missing subtitles/lyrics")
        self.auto_fetch.setToolTip("When a folder opens, download the best subtitles for videos and lyrics for songs that have none")
        self.auto_fetch.setChecked(bool(self.settings.value("auto_fetch_extras", False, bool)))
        self._scan_id, self._scanned_dirs = 0, set()
        panel.addWidget(self.playlist_view)
        clear = self._button("list-x", "Clear", "Stop and empty the playlist (files are kept)", self.clear_playlist)
        clear.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        row = QHBoxLayout()
        row.addWidget(clear)
        self.auto_fetch.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)  # never blocks narrowing the window
        row.addWidget(self.auto_fetch, 1)
        panel.addLayout(row)
        splitter = QSplitter()
        splitter.addWidget(media)
        splitter.addWidget(self.playlist_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([700, 250])

        self.seek = SeekSlider(Qt.Orientation.Horizontal)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.time_label = QLabel("0:00 / 0:00")

        self.status = QLabel()
        self._add_log_menu()
        # The playing file's name above the video; the full path is in its tooltip.
        self.file_label = QLabel(textFormat=Qt.TextFormat.RichText, textInteractionFlags=Qt.TextInteractionFlag.TextSelectableByMouse)
        self.file_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.file_label.setStyleSheet("font-weight: bold; padding: 2px 4px;")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.play_btn = self._button("play", "Play", "Play/Pause (Space)", self.toggle_play)
        self.mute_btn = self._button("volume-2", "Mute", "Mute (M)", self.toggle_mute)
        self.loop_btn = self._button("repeat", LOOP_MODES[0], "Loop mode (L)", self.cycle_loop)
        self.shuffle_btn = self._button("shuffle", "Shuffle", "Shuffle (H)", None)
        self.shuffle_btn.setCheckable(True)
        self.audio_btn = self._button("audio-lines", "Audio", "Audio track (Ctrl+A)", None)
        self.sub_btn = self._button("captions", "Subs", "Subtitles (V)", None)
        self.tv_btn = self._button("tv", "Live TV", "Live TV playlists (Edit sources… changes the list)", None)
        for btn in (self.audio_btn, self.sub_btn, self.tv_btn):
            btn.setMenu(QMenu(btn))
            btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.tv_btn.menu().aboutToShow.connect(self._fill_tv_menu)  # re-read each time, so edits need no restart

        self.speed = QComboBox(focusPolicy=Qt.FocusPolicy.NoFocus, toolTip="Speed ([ / ] / Backspace)")
        self.speed.addItems([f"{s:g}x" for s in SPEEDS])
        self.speed.setCurrentIndex(SPEEDS.index(1.0))
        self.speed.currentIndexChanged.connect(lambda i: self.player.setPlaybackRate(SPEEDS[i]))

        self.volume = QSlider(Qt.Orientation.Horizontal, maximumWidth=110, focusPolicy=Qt.FocusPolicy.NoFocus)
        self.volume.setRange(0, 100)
        self.volume.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        self.volume.setValue(int(self.settings.value("volume", 80)))
        self.seek.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        controls = QToolBar(iconSize=QSize(20, 20))
        controls.setStyleSheet("QToolButton { font-size: 8pt; }")  # the labels under the icons; overflows into a » menu, so the row never blocks shrinking the window
        for w in (
            self._button("skip-back", "Prev", "Previous (P / PgUp)", self.play_previous),
            self.play_btn,
            self._button("square", "Stop", "Stop (S)", self.player.stop),
            self._button("skip-forward", "Next", "Next (N / PgDn)", self.play_next),
            self.loop_btn,
            self.shuffle_btn,
            self.speed,
            None,  # a separator between groups: playback | subtitles and lyrics | file | view | sources
            self.audio_btn,
            self.sub_btn,
            self._button("download", "Get subs", "Download subtitles (Ctrl+V)", self.search_subtitles),
            self._button("mic-vocal", "Lyrics", "Search lyrics (Y)", self.search_lyrics),
            self._button("search", "Identify", "Find this song's artist and title, and rename the file (W)", self.identify_song),
            self._button("type", "Transcribe", "Listen to the whole song: time its lyrics, or write down its words", self.transcribe_song),
            self._button("timer", "Sync", "Sync plain lyrics: press as each line starts (T)", self.sync_lyrics),
            None,
            self._button("camera", "Snapshot", "Save frame as PNG (Ctrl+S)", self.snapshot),
            self._button("info", "Info", "Media info (I)", self.show_info),
            self._button("trash-2", "Delete", "Delete file and its subtitles/lyrics (Delete)", self.delete_current),
            None,
            self._button("list-music", "Playlist", "Playlist (Ctrl+L)", self.toggle_playlist),
            self._button("maximize", "Full", "Fullscreen (F / Enter / double-click)", self.toggle_fullscreen),
            self._button("zoom-in", "Zoom in", "Zoom the video in (+ / Ctrl+wheel)", lambda: self.change_zoom(1)),
            self._button("zoom-out", "Zoom out", "Zoom the video out (-)", lambda: self.change_zoom(-1)),
            None,
            self.tv_btn,
            self._button("folder-open", "Open", "Open file (Ctrl+O)", self.open_dialog),
        ):
            controls.addSeparator() if w is None else controls.addWidget(w)
        # The toolbar gives a label that ignores its text no width, so a box takes the free space for it.
        status_box = QWidget(minimumWidth=250)
        status_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        QHBoxLayout(status_box).addWidget(self.status)
        controls.addWidget(status_box)
        controls.addWidget(self.mute_btn)
        controls.addWidget(self.volume)

        seek_row = QHBoxLayout()
        seek_row.addWidget(self.seek, 1)
        seek_row.addWidget(self.time_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.file_label)
        layout.addWidget(splitter, 1)
        layout.addLayout(seek_row)
        layout.addWidget(controls)
        # Wide enough for every button and the status text: what has no room hides in the » menu.
        self.resize(min(controls.sizeHint().width() + 8, self.screen().availableGeometry().width()), 600)

        self.player.durationChanged.connect(self._on_duration)
        self.player.positionChanged.connect(self._on_position)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.errorOccurred.connect(lambda _e, msg: self._show_error(msg))
        self.player.hasVideoChanged.connect(self._update_view)
        self.player.metaDataChanged.connect(self._update_view)
        self.player.tracksChanged.connect(self._rebuild_track_menus)

        # Keys are handled app-wide: inside TC the docked window rarely owns Qt focus.
        QApplication.instance().installEventFilter(self)
        QApplication.instance().aboutToQuit.connect(self._save_state)
        if parent_hwnd:
            embed_widget_into_hwnd(self, parent_hwnd)
            # Quit once TC's host window is gone, however it went (Esc, TC exit or crash): TC's terminate only hits
            # the venv launcher process, so without this the real player kept playing on its own.
            self._host_watch = QTimer(self, interval=500, timeout=self._check_host)
            self._host_watch.start()

    def _check_host(self) -> None:
        if not is_valid_hwnd(self.parent_hwnd):
            QApplication.quit()

    def _icon(self, name: str):
        return icon(name, self.palette().buttonText().color().name())  # follows the light/dark theme

    def _button(self, name: str, text: str, tip: str, slot) -> QToolButton:
        btn = QToolButton(toolTip=tip, text=text, icon=self._icon(name), focusPolicy=Qt.FocusPolicy.NoFocus, autoRaise=True)
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        if slot is not None:
            btn.clicked.connect(slot)
        return btn

    # ---------------------------------------------------------------- loading
    @property
    def local(self) -> Path | None:
        """The current entry if it is a local file; streams have no resume, lyrics, sidecars or tags."""
        return self.current if isinstance(self.current, Path) else None

    def load_file(self, target: str | Path, epg: str = "") -> None:
        """Open a media file, an .m3u/.m3u8 file or a URL (TC, CLI, drops, Open dialog, Ctrl+U)."""
        target = str(target).strip()
        self._list_reply = None  # a list still downloading must not replace what is opened now
        if URL_RE.match(target):
            if QUrl(target).path().lower().endswith(tuple(f".{e}" for e in PLAYLIST_EXTENSIONS)):
                self.status.setText(f"Downloading {target}")
                request = QNetworkRequest(QUrl(target))
                request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, APP_NAME)
                reply = self._list_reply = self.net.get(request)
                reply.finished.connect(lambda: self._on_list_reply(reply, epg))
            else:
                self._set_playlist([(target, target, {})])
            return
        path = Path(target)
        if path.is_dir():
            files = folder_playlist(path)
            if files:
                self._set_playlist([(p, p.name, {}) for p in files])
                self._scan_folder(files)
            else:
                self.status.setText(f"No media in {path}")
        elif not path.is_file():
            self.status.setText(f"Not found: {path}")
        elif path.suffix[1:].lower() in PLAYLIST_EXTENSIONS:
            self._open_list(read_text(path), path, epg)
        elif path in self.playlist:
            self._play(path)
        else:
            self._set_playlist([(p, p.name, {}) for p in folder_playlist(path)], path)
            self._scan_folder(self.playlist)

    def _scan_folder(self, files: list[Path]) -> None:
        """With the box ticked, fetch the best subtitles/lyrics for every file of a newly opened folder lacking them."""
        folder = files[0].parent if files else None
        if not self.auto_fetch.isChecked() or folder is None or folder in self._scanned_dirs:
            return
        self._scanned_dirs.add(folder)  # once per session: files with nothing online are not asked again on every open
        self._scan_id += 1
        scan, langs = self._scan_id, str(self.settings.value("subtitle_languages", "en"))

        def work():
            videos, songs = missing_extras(files)
            todo, got = videos + songs, 0
            for i, path in enumerate(todo, 1):
                if scan != self._scan_id:  # another folder was opened: stop
                    return None
                self._bg_done.emit(self.status.setText, f"Fetching subtitles/lyrics {i}/{len(todo)}: {path.name}")
                try:  # one file failing (no match, provider down) must not stop the rest
                    saved = fetch_best_subtitles(path, langs) if path in videos else fetch_best_lyrics(path)
                except Exception:
                    saved = []
                if saved:
                    got += 1
                    self._bg_done.emit(self._on_extra_saved, (path, saved[0]))
            return got, len(todo)

        self._in_background(work, self._on_scan_done)

    def _on_scan_done(self, result) -> None:
        if isinstance(result, tuple):
            got, todo = result
            self.status.setText(f"Folder scan: fetched {got} of {todo} missing subtitles/lyrics" if todo else "Folder scan: nothing missing")
        elif isinstance(result, Exception):
            self.status.setText(f"Folder scan failed: {result}")

    def _on_extra_saved(self, item: tuple[Path, Path]) -> None:
        """Show what the folder scan fetched if it belongs to the file now playing."""
        path, saved = item
        if path != self.current:
            return
        if saved.suffix == ".lrc":
            self._show_lyrics(parse_lyrics(read_text(saved)))
        else:
            self.sub_files = subtitle_files(path)
            self._select_sub(saved)

    def _on_list_reply(self, reply: QNetworkReply, epg: str = "") -> None:
        reply.deleteLater()
        if reply is not self._list_reply:
            return
        self._list_reply = None
        url = reply.url().toString()  # after redirects, so relative entries resolve correctly
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self.status.setText(f"Cannot open {url}: {reply.errorString()}")
            return
        self._open_list(decode_text(bytes(reply.readAll())), url, epg)

    def _open_list(self, text: str, source: Path | str, epg: str = "") -> None:
        name = source.name if isinstance(source, Path) else source
        if "#EXT-X-" in text:  # an HLS stream, not a list of entries
            self._set_playlist([(source, name, {})])
            return
        entries = sorted(parse_m3u(text, source.parent if isinstance(source, Path) else source), key=lambda e: e[1].casefold())
        if entries:
            self.epg_urls = [epg] if epg else m3u_epg_urls(text)
            self._set_playlist(entries)
        else:
            self.status.setText(f"No entries in {name}")

    def _set_playlist(self, entries: list[tuple[Path | str, str, dict[str, str]]], start: Path | str | None = None) -> None:
        self.playlist = [location for location, _, _ in entries]
        self.playlist_view.clear()
        for _, name, attrs in entries:
            item = QListWidgetItem(name)
            item.setToolTip(attrs.get("group-title", ""))
            item.setData(Qt.ItemDataRole.UserRole, attrs)
            self.playlist_view.addItem(item)
        self._apply_filter(self.filter.text())
        if start is None:  # the first entry the filter shows: with "Greece" typed, not an Albanian channel
            start = next((p for i, p in enumerate(self.playlist) if not self.playlist_view.item(i).isHidden()), self.playlist[0])
        self._play(start)

    def clear_playlist(self) -> None:
        self._save_position()
        self._list_reply = None  # a list still downloading must not refill it
        self._scan_id += 1  # stops a folder scan still running
        self.player.stop()
        self.player.setSource(QUrl())
        self.current, self.title, self._error, self._loading = None, "", "", False
        self.playlist, self.epg_urls, self.subs, self.sub_files, self.sub_file = [], [], [], [], None
        self.playlist_view.clear()
        self.video.videoSink().setSubtitleText("")
        self._show_lyrics([])
        self.setWindowTitle(APP_NAME)
        self.status.setText("Playlist cleared")
        self.file_label.clear()
        self.file_label.setToolTip("")
        self.time_label.setText("0:00 / 0:00")
        self._update_view()

    def _apply_filter(self, text: str) -> None:
        text = text.casefold()
        for i in range(self.playlist_view.count()):
            item = self.playlist_view.item(i)
            item.setHidden(text not in f"{item.text()}\n{item.toolTip()}".casefold())

    def _play(self, target: Path | str) -> None:
        """Play an entry of the current playlist."""
        self._save_position()
        self.current = target
        # only a stream's host: its address may hold a private key
        log.info("Opening %s", target if isinstance(target, Path) else QUrl(target).host())
        row = self.playlist.index(target)
        self.playlist_view.setCurrentRow(row)
        self.title = self.playlist_view.item(row).text()
        self.setWindowTitle(f"{self.title} - {APP_NAME}")
        self.status.setText(self.title)
        if isinstance(target, Path):
            self.file_label.setText(html.escape(target.name))
        else:  # a stream: its channel name in red before the address, unless the name is the address
            name = f"<span style='color:#E5484D'>{html.escape(self.title)}</span>&nbsp;&nbsp; " if self.title != target else ""
            self.file_label.setText(name + html.escape(target))
        self.file_label.setToolTip(str(target))
        self._pending_resume, self.subs, self._sub_text, self._error = 0, [], None, ""
        self._loading = False
        self.sub_files, self.sub_file = [], None
        self.sub_delay = 0
        self.video.videoSink().setSubtitleText("")
        if isinstance(target, str):
            self._show_lyrics([])
            # A stream can take seconds to connect: say what is loading until it loads, also on a channel change.
            self._loading = True
            self.status.setText(f"Loading {self.title}: {target}")
            self._update_view()
            self.player.setSource(QUrl(target))
            self.player.play()
            return
        path = target
        self.settings.setValue("last_dir", str(path.absolute().parent))
        self._pending_resume = int(self.settings.value(self._resume_key(path), 0))
        local = next((p for p in (path.with_suffix(".lrc"), path.with_suffix(".txt")) if p.is_file()), None)
        # Own .lrc/.txt first (it may be a deliberate pick), then the song's tags; online search comes later.
        text = read_text(local) if local else tag_lyrics(path)
        self._show_lyrics(parse_lyrics(text) if text else [])
        self.sub_files = subtitle_files(path)
        if self.sub_files:
            self._select_sub(self.sub_files[0])
            self.status.setText(f"{self.title} | subtitles: {self.sub_files[0].name} (V switches)")
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.player.play()

    def delete_current(self) -> None:
        """Delete the playing file and its sidecars (subtitles, lyrics, cover...) after a confirmation."""
        path = self.local
        if path is None:
            return
        answer = QMessageBox.question(
            self, "Confirm Delete",
            f"Are you sure you want to permanently delete:\n{path.name}\nand all associated subtitles/metadata?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        row = self.playlist.index(path)
        self.player.stop()
        self.player.setSource(QUrl())  # release the file handle before deleting
        QApplication.processEvents()
        deleted, failed = 0, []
        sidecars = [p for p in path.parent.glob(f"{glob.escape(path.stem)}.*") if p != path and p.suffix.lower() in SIDECAR_SUFFIXES]
        for f in [path, *sidecars]:
            try:
                f.unlink()
                deleted += 1
            except OSError:
                failed.append(f.name)
        self.settings.remove(self._resume_key(path))
        self.current = None
        self.playlist.pop(row)
        self.playlist_view.takeItem(row)
        self.status.setText(f"Deleted {deleted} file(s)" + (f"; could not delete {', '.join(failed)}" if failed else ""))
        if self.playlist:
            self._play(self.playlist[min(row, len(self.playlist) - 1)])
        else:
            self.file_label.clear()
            self.file_label.setToolTip("")

    def open_dialog(self) -> None:
        exts = " ".join(f"*.{e}" for e in MEDIA_EXTENSIONS + PLAYLIST_EXTENSIONS)
        start = self.settings.value("last_dir", "C:\\")
        if not Path(start).is_dir():
            start = "C:\\"
        name, _ = QFileDialog.getOpenFileName(self, "Open media", start, f"Media ({exts});;All files (*)")
        if name:
            self.load_file(name)

    def show_guide(self) -> None:
        if not self.epg_urls:
            self.status.setText("This playlist names no TV guide (x-tvg-url)")
            return
        self.guide = self.guide or GuideWindow(self)
        self.guide.open()

    def open_url(self) -> None:
        url, ok = QInputDialog.getText(self, "Open URL", "Stream or playlist URL (http, https, rtsp, ...):")
        if ok and url.strip():
            self.load_file(url)

    def _step(self, delta: int) -> Path | str | None:
        if not self.playlist or self.current is None:
            return None
        if self.shuffle_btn.isChecked() and len(self.playlist) > 1:
            return random.choice([p for p in self.playlist if p != self.current])
        i = self.playlist.index(self.current) + delta
        if 0 <= i < len(self.playlist):
            return self.playlist[i]
        return self.playlist[i % len(self.playlist)] if self.loop_mode == 2 else None

    def play_next(self) -> None:
        if target := self._step(1):
            self._play(target)

    def play_previous(self) -> None:
        if self.player.position() > 3000:  # like most players: first press restarts the track
            self.player.setPosition(0)
        elif target := self._step(-1):
            self._play(target)

    # --------------------------------------------------------------- controls
    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def toggle_mute(self) -> None:
        self.audio.setMuted(not self.audio.isMuted())
        muted = self.audio.isMuted()
        self.mute_btn.setIcon(self._icon("volume-x" if muted else "volume-2"))
        self.mute_btn.setText("Unmute" if muted else "Mute")

    def cycle_loop(self) -> None:
        self.loop_mode = (self.loop_mode + 1) % len(LOOP_MODES)
        self.loop_btn.setText(LOOP_MODES[self.loop_mode])
        self.loop_btn.setIcon(self._icon("repeat-1" if self.loop_mode == 1 else "repeat"))

    def seek_by(self, ms: int) -> None:
        self.player.setPosition(max(0, min(self.player.duration(), self.player.position() + ms)))

    def frame_step(self, direction: int) -> None:
        self.player.pause()
        fps = self.player.metaData().value(QMediaMetaData.Key.VideoFrameRate) or 25.0
        self.seek_by(direction * max(1, round(1000 / float(fps))))

    def change_speed(self, delta: int) -> None:
        self.speed.setCurrentIndex(max(0, min(len(SPEEDS) - 1, self.speed.currentIndex() + delta)))

    def cycle_aspect(self) -> None:
        self.aspect_index = (self.aspect_index + 1) % len(ASPECT_MODES)
        self.video.setAspectRatioMode(ASPECT_MODES[self.aspect_index])
        self.status.setText(f"Aspect: {ASPECT_MODES[self.aspect_index].name}")

    def toggle_playlist(self) -> None:
        self.playlist_panel.setVisible(not self.playlist_panel.isVisible())

    @property
    def tv_sources_path(self) -> Path:
        return Path(self.settings.fileName()).parent / "live_tv.json"  # next to the settings, e.g. %APPDATA%\TCMediaPlayer

    def _add_log_menu(self) -> None:
        """Right-click on the status text: how much the log tells, and the log itself."""
        self.log_path = Path(self.settings.fileName()).with_name("TCMediaPlayer.log")
        level = str(self.settings.value("log_level", "INFO"))
        logfile.start(self.log_path, level)
        group = QActionGroup(self)
        for name, text in zip(logfile.LEVELS, ("Errors only", "Warnings", "Steps (normal)", "Everything (debug)")):
            action = QAction(f"Log: {text}", self, checkable=True, checked=name == logfile.set_level(level))
            action.triggered.connect(lambda _=False, name=name: self.settings.setValue("log_level", logfile.set_level(name)))
            group.addAction(action)
            self.status.addAction(action)
        show = QAction("Open log", self)
        show.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.log_path))))
        self.status.addAction(show)
        self.status.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)

    def _fill_tv_menu(self) -> None:
        menu = self.tv_btn.menu()
        menu.clear()
        try:
            sources = live_tv_sources(self.tv_sources_path)
        except (OSError, ValueError) as exc:  # a typo in the user's file must not break the menu
            sources = []
            self.status.setText(f"Cannot read {self.tv_sources_path.name}: {exc}")
        for name, url, epg in sources:
            menu.addAction(name or url, lambda _=False, url=url, epg=epg: self.live_tv(url, epg))
        menu.addSeparator()
        menu.addAction("Edit sources…", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.tv_sources_path))))

    def live_tv(self, source: str, epg: str = "") -> None:
        """Open a Live TV playlist; the playlist panel opens so a country or channel can be typed in its filter."""
        self.playlist_panel.show()
        self.filter.setFocus()
        self.load_file(source, epg)

    def toggle_fullscreen(self) -> None:
        for page in (self.video_box, self.art_page):
            if page.isFullScreen():
                page.setWindowFlags(Qt.WindowType.Widget)
                page.showNormal()
                return
        page = self.video_box if self.player.hasVideo() else self.art_page
        page.setWindowFlags(Qt.WindowType.Window)
        page.showFullScreen()

    def change_zoom(self, step: int) -> None:
        self.zoom = min(4.0, max(1.0, self.zoom + 0.25 * step))
        self._place_video()
        self.status.setText(f"Zoom: {self.zoom:.0%}")

    def _place_video(self) -> None:
        """The video is `zoom` times its box and centred, but the bottom of the picture, where subtitles are
        drawn, stays in view: a full-height picture zooms from its bottom edge, a letterboxed one from its centre."""
        w, h, z = self.video_box.width(), self.video_box.height(), self.zoom
        vw, vh = w * z, h * z
        y = (h - vh) / 2
        size = self.video.videoSink().videoSize()
        if z > 1:
            picture = vh  # Stretch and Fill modes fill the widget's height
            if self.video.aspectRatioMode() == Qt.AspectRatioMode.KeepAspectRatio and size.width() > 0:
                picture = min(vh, vw * size.height() / size.width())
            y = min(y, h - (vh + picture) / 2)
        self.video.setGeometry(round((w - vw) / 2), round(y), round(vw), round(vh))

    # ----------------------------------------------------------------- lyrics
    def _show_lyrics(self, lines: list[tuple[int, str]]) -> None:
        self.lyrics, self._lyric_index, self._taps = lines, None, None
        self.lyrics_view.setVisible(bool(lines))
        if lines and lines[0][0] < 0:
            self.lyrics_view.setHtml(f"<div align=center style='color:{AHEAD}'>" + "<br>".join(html.escape(t) for _, t in lines) + "</div>")
        else:
            self._render_lyrics(self.player.position())

    def _render_lyrics(self, pos: int) -> None:
        if self._taps is not None:
            while self._taps and self._taps[-1] > pos:  # went back to redo some lines
                self._taps.pop()
            i = len(self._taps) - 1
        elif not self.lyrics or self.lyrics[0][0] < 0:
            return
        else:
            i = bisect.bisect_right(self.lyrics, pos, key=lambda line: line[0]) - 1
        if i == self._lyric_index:
            return
        self._lyric_index = i
        rows = []
        for j in range(max(0, i - 4), min(len(self.lyrics), i + 6)):
            text = html.escape(self.lyrics[j][1]) or "&nbsp;"
            if j == i:
                rows.append(f"<p style='font-size:22pt; font-weight:600; color:{NOW}'>{text}</p>")
            else:
                rows.append(f"<p style='color:{SUNG if j < i else AHEAD}'>{text}</p>")
        self.lyrics_view.setHtml("<div align=center>" + "".join(rows) + "</div>")

    def sync_lyrics(self) -> None:
        """First call restarts the song; each further call marks the start of the next line; the last one saves."""
        if self._taps is None:
            lines = [(-1, text.strip()) for ms, text in self.lyrics if ms < 0 and text.strip()]
            if self.local is None or self.player.hasVideo() or not lines:
                self.status.setText("Sync needs an audio file with plain lyrics (Y searches for them)")
                return
            self._show_lyrics(lines)
            self._taps = []
            self.player.setPosition(0)
            self.player.play()
            self._render_lyrics(0)
            self.status.setText("Press T as each line starts (Left: go back and redo, Esc: cancel)")
            return
        pos = self.player.position()
        if self._taps and pos <= self._taps[-1]:
            return
        self._taps.append(pos)
        self._render_lyrics(pos)
        if len(self._taps) == len(self.lyrics):
            self.status.setText("Lyrics synced and saved")
            self._use_lyrics(self.local, to_lrc(self._taps, [text for _, text in self.lyrics]))

    def _whisper(self, action: str) -> tuple[str, str] | None:
        """ffmpeg and the Whisper model (asked for once), or None with the reason in the status line."""
        ffmpeg = shutil.which("ffmpeg.exe")
        if not ffmpeg:
            self.status.setText(f"{action} needs a full ffmpeg build on the Windows PATH")
            return None
        model = str(self.settings.value("whisper_model", ""))
        if not Path(model).is_file():
            model, _ = QFileDialog.getOpenFileName(self, "Whisper model file", "", "Whisper model (ggml-*.bin)")
            if not model:
                return None
        if not model.isascii():
            self.status.setText("Whisper cannot open a model whose folder or file name has non-English letters")
            return None
        self.settings.setValue("whisper_model", model)
        return ffmpeg, model

    def transcribe_song(self) -> None:
        """Listen to the whole song and save everything heard as timed lyrics, written as the matching lines of the
        lyrics it has (if any); saved lyrics are replaced after asking."""
        path, duration = self.local, self.player.duration() / 1000
        if path is None or path in self._syncing:
            return
        if self.player.hasVideo() or not 0 < duration <= identify.LONGEST:
            self.status.setText("Only single songs can be transcribed (audio files up to 15 minutes)")
            return
        if (tools := self._whisper("Transcribing")) is None:
            return
        lyrics = [text for _, text in self.lyrics]
        language = identify.lyrics_language(lyrics)
        self._syncing.add(path)
        self.status.setText(f"Transcribing {path.name} (about {max(1, round(duration / 180))} min)…")
        self._in_background(lambda: identify.guided(identify.transcribe_song(path, *tools, duration, language, lyrics), lyrics),
                            lambda result: self._on_transcribed(path, result))

    def _on_transcribed(self, path: Path, lines) -> None:
        self._syncing.discard(path)
        if isinstance(lines, Exception):
            self.status.setText(f"Could not transcribe {path.name}: {lines}")
        elif not lines:
            self.status.setText(f"No words were heard in {path.name}; nothing was changed")
        elif path == self.current and self._taps is None:
            self._use_lyrics(path, to_lrc([ms for ms, _ in lines], [text for _, text in lines]), manual=True)
            self.status.setText(f"Lyrics written down from the song: {path.name}")

    def identify_song(self) -> None:
        """Listen to some lines of this song, match them with lyrics found online and rename the file."""
        path, duration = self.local, self.player.duration() / 1000
        if path is None or self._identifying:
            return
        if self.player.hasVideo() or not 0 < duration <= identify.LONGEST:
            self.status.setText("Only single songs can be identified (audio files up to 15 minutes)")
            return
        if (tools := self._whisper("Identifying")) is None:
            return
        ffmpeg, model = tools
        token_file = Path(self.settings.fileName()).with_name("genius_token.txt")  # optional, for songs that are not Greek
        token = read_text(token_file).strip().lstrip("\ufeff") if token_file.is_file() else ""
        self._identifying = True
        self.status.setText(f"Identifying {path.name}…")
        self._in_background(lambda: identify.matches(path.stem, identify.listen(path, duration, ffmpeg, model), token),
                            lambda result: self._on_identified(path, result))

    def _on_identified(self, path: Path, result) -> None:
        self._identifying = False
        if isinstance(result, Exception):
            self.status.setText(f"Could not identify {path.name}: {result}")
        elif not result:
            self.status.setText(f"Not identified, so nothing was changed: {path.name}")
        else:
            row = 0
            if len(result) > 1:
                names = [f"{i}. {' - '.join(filter(None, m[1:]))}  ({m[0]:.0%})" for i, m in enumerate(result, 1)]
                name, ok = QInputDialog.getItem(self, "Identify song", f"Several matches for {path.name}\n(the likeliest is first):",
                                                names, 0, False)
                if not ok:
                    self.status.setText(f"Nothing was changed: {path.name}")
                    return
                row = names.index(name)
            _, artist, title = result[row]
            self._rename_song(path, identify.song_path(path, artist, title), {"artist": [artist] if artist else [], "title": [title]})

    def undo_identify(self) -> None:
        if self._identified is None:
            self.status.setText("No identified song to undo")
            return
        new, old, tags = self._identified
        self._rename_song(new, old, tags)

    def _rename_song(self, path: Path, target: Path, names: dict[str, list[str]]) -> None:
        """Rename a song with its lyrics files and set its tags; never replaces another file."""
        if target != path and target.exists() and not target.samefile(path):  # samefile: only upper/lower case differs
            self.status.setText(f"Not renamed: {target.name} already exists")
            return
        playing, position = path == self.current, self.player.position()
        if playing:
            self.player.stop()
            self.player.setSource(QUrl())  # release the file handle before renaming
            QApplication.processEvents()
        sidecars = [p for p in path.parent.glob(f"{glob.escape(path.stem)}.*") if p != path and p.suffix.lower() in SIDECAR_SUFFIXES]
        problem, old = "", None
        try:
            path.rename(target)
            for f in sidecars:
                new = target.with_name(target.stem + f.name[len(path.stem):])
                if not new.exists():
                    f.rename(new)
        except OSError as e:
            problem = f"; {e.strerror}"
        if not target.exists():
            target = path
        else:
            try:
                old = identify.write_names(target, names)
            except Exception as e:  # mutagen raises many error types; the new name is still useful
                problem += f"; tags not written ({e})"
            undone = self._identified is not None and self._identified[:2] == (path, target)
            self._identified = None if undone else (target, path, old or {})
        if path in self.playlist:
            row = self.playlist.index(path)
            self.playlist[row] = target
            self.playlist_view.item(row).setText(target.name)
        if playing:
            self.current = None  # the old name must not get a saved position
            self._play(target)
            self._pending_resume = position
        self.status.setText((f"Now named {target.name}" if target != path else f"Name unchanged: {path.name}") + problem)

    def _song_names(self, path: Path) -> tuple[str, str]:
        meta = self.player.metaData()
        title = meta.stringValue(QMediaMetaData.Key.Title)
        artist = meta.stringValue(QMediaMetaData.Key.ContributingArtist) or meta.stringValue(QMediaMetaData.Key.AlbumArtist)
        if not title:  # "Artist - Title.mp3"
            artist, _, title = path.stem.rpartition(" - ")
        return artist.strip(), title.strip()

    def _lyrics_message(self, text: str) -> None:
        self.lyrics_view.setHtml(f"<div align=center style='color:{AHEAD}'>{html.escape(text)}</div>")
        self.lyrics_view.show()

    def search_lyrics(self) -> None:
        if self.local is None:
            return
        if self.player.hasVideo():
            self.status.setText("Lyrics are shown for audio files")
            return
        artist, title = self._song_names(self.local)
        text, ok = QInputDialog.getText(self, "Search lyrics", "Artist - Title:", text=f"{artist} - {title}" if artist else title)
        if ok and text.strip():
            self._fetch_lyrics(self.local, text.strip())

    def _fetch_lyrics(self, path: Path, free_text: str = "") -> None:
        query = QUrlQuery()
        if free_text:
            query.addQueryItem("q", free_text)
        else:
            artist, title = self._song_names(path)
            query.addQueryItem("track_name", title)
            if artist:
                query.addQueryItem("artist_name", artist)
        if free_text or not self.lyrics:  # else plain lyrics stay on screen while a timed version is looked up
            self._lyrics_message("Searching lyrics…")
        url = QUrl(LYRICS_API)
        url.setQuery(query)
        self._get(url, lambda reply: self._on_lyrics_reply(reply, path, free_text))

    def _on_lyrics_reply(self, reply: QNetworkReply, path: Path, free_text: str = "") -> None:
        manual = bool(free_text)
        if path != self.current:
            return
        try:
            results = json.loads(bytes(reply.readAll()))
        except ValueError:
            results = None
        if self.lyrics and not manual:
            if self.lyrics[0][0] < 0 and self._taps is None:
                plain = "\n".join(line for _, line in self.lyrics)
                if text := pick_timed_lyrics(results, self.player.duration() / 1000, plain):
                    self._use_lyrics(path, text)
            return
        greek = (free_text or self._song_names(path)[1]).replace(" - ", " ")
        greek = greek if GREEK.search(greek) else ""
        if reply.error() != QNetworkReply.NetworkError.NoError and not greek:
            self._lyrics_message(f"Lyrics search failed: {reply.errorString()}")
            return
        text = pick_lyrics(results, self.player.duration() / 1000)
        if text:
            self._use_lyrics(path, text, manual)
        elif greek:
            self._fetch_greek_lyrics(path, greek, manual)
        else:
            self._lyrics_message("No lyrics found. Press Y (or the Lyrics button) to search by other words.")

    def _get(self, url: QUrl, done) -> None:
        request = QNetworkRequest(url)
        request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, APP_NAME)
        reply = self.net.get(request)
        reply.finished.connect(lambda: (reply.deleteLater(), done(reply)))

    def _fetch_greek_lyrics(self, path: Path, query: str, manual: bool) -> None:
        self._lyrics_message("Searching stixoi.info…")
        url = QUrl(f"{GREEK_LYRICS}/search")
        params = QUrlQuery()
        params.addQueryItem("q", query)
        url.setQuery(params)
        self._get(url, lambda reply: self._on_greek_search(reply, path, query, manual))

    def _on_greek_search(self, reply: QNetworkReply, path: Path, query: str, manual: bool) -> None:
        if path != self.current or (self.lyrics and not manual):
            return
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self._lyrics_message(f"Lyrics search failed: {reply.errorString()}")
            return
        hits = parse_stixoi_search(decode_text(bytes(reply.readAll())))
        if manual and hits:  # the words may be part of a title, an artist or a line: let the user pick
            labels = [f"{title}  ·  {credits}" for _, title, credits in hits]
            label, ok = QInputDialog.getItem(self, "Greek lyrics (stixoi.info)", "Song:", labels, 0, False)
            hits = [hits[labels.index(label)]] if ok else []
        else:  # automatic: only a song with exactly this title, never a guess
            hits = [hit for hit in hits if title_key(hit[1]) == title_key(query)]
        if not hits:
            self._lyrics_message("No lyrics found. Press Y (or the Lyrics button) to search by other words.")
            return
        self._get(QUrl(GREEK_LYRICS + hits[0][0]), lambda r: self._on_greek_song(r, path, manual))

    def _on_greek_song(self, reply: QNetworkReply, path: Path, manual: bool) -> None:
        if path != self.current or (self.lyrics and not manual):
            return
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self._lyrics_message(f"Lyrics download failed: {reply.errorString()}")
        elif text := parse_stixoi_song(decode_text(bytes(reply.readAll()))):
            self._use_lyrics(path, text, manual)
        else:
            self._lyrics_message("The stixoi.info page has no lyrics (its layout may have changed)")

    def _use_lyrics(self, path: Path, text: str, manual: bool = False) -> None:
        """Show and save lyrics; a manual search may replace any saved ones, after a confirmation."""
        self._show_lyrics(parse_lyrics(text))
        problems = []
        lrc = path.with_suffix(".lrc")
        overwrite = manual and (lrc.is_file() or bool(tag_lyrics(path)))
        if overwrite and QMessageBox.question(
            self, "Lyrics", f"Overwrite saved lyrics?\n{path.name}"
        ) != QMessageBox.StandardButton.Yes:
            self.status.setText("Lyrics shown, not saved")
            return
        try:  # cache next to the song; "x" never overwrites a user's file
            if lrc.is_file() and (overwrite or LRC_TAG.search(text) and not LRC_TAG.search(read_text(lrc))):
                lrc.rename(unused_path(path.with_suffix(".lrc.bak")))
            with lrc.open("x", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as exc:
            problems.append(f".lrc not saved ({exc})")
        try:
            save_tag_lyrics(path, text, overwrite)
        except Exception as exc:  # mutagen raises many types; the song file must just stay as it was
            problems.append(f"tag not saved ({exc})")
        if problems:
            self.status.setText("Lyrics shown; " + "; ".join(problems))

    def snapshot(self) -> None:
        image = self.video.videoSink().videoFrame().toImage()
        if image.isNull() or self.current is None:
            self.status.setText("No video frame to save")
            return
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation))
        stamp = format_time(self.player.position()).replace(":", "-")
        name = self.local.stem if self.local else re.sub(r'[\\/:*?"<>|]+', "_", self.title)[:80]
        target = folder / f"{name}_{stamp}_{datetime.now():%H%M%S}.png"
        ok = image.save(str(target))
        self.status.setText(f"Saved {target}" if ok else f"Could not save {target}")

    def show_info(self) -> None:
        meta = self.player.metaData()
        # Not meta.keys(): PyQt6 crashes converting that list, so walk the enum instead.
        lines = [f"<b>{k.name}</b>: {html.escape(meta.stringValue(k))}" for k in QMediaMetaData.Key if meta.stringValue(k)]
        lines.insert(0, f"<b>File</b>: {self.current}")
        QMessageBox.information(self, "Media info", "<br>".join(lines))

    def _rebuild_track_menus(self) -> None:
        audio = [(i, self._track_label(i, t)) for i, t in enumerate(self.player.audioTracks())]
        for btn, options, active, setter in (
            (self.audio_btn, audio, self.player.activeAudioTrack(), self.player.setActiveAudioTrack),
            (self.sub_btn, self._sub_options(), self._sub_choice(), self._select_sub),
        ):
            menu = btn.menu()
            menu.clear()
            for choice, label in options:
                action = QAction(label, menu, checkable=True, checked=choice == active)
                action.triggered.connect(lambda _=False, c=choice, setter=setter: (setter(c), self._rebuild_track_menus()))
                menu.addAction(action)
            btn.setEnabled(any(choice is not None for choice, _ in options))

    def _sub_options(self) -> list[tuple[int | Path | None, str]]:
        """Every subtitle choice: off, the video's own tracks, then the external files next to it."""
        tracks = [(i, self._track_label(i, t)) for i, t in enumerate(self.player.subtitleTracks())]
        return [(None, "Off"), *tracks, *((p, f"{p.name} (file)") for p in self.sub_files)]

    def _sub_choice(self) -> int | Path | None:
        track = self.player.activeSubtitleTrack()
        return self.sub_file or (track if track >= 0 else None)

    def _select_sub(self, choice: int | Path | None) -> None:
        """Show an embedded track (index), an external file (Path) or nothing (None); only one at a time."""
        path = choice if isinstance(choice, Path) else None
        try:
            self.subs = parse_subtitles(read_text(path)) if path else []
        except OSError as exc:  # deleted or locked since the folder was read
            self.status.setText(f"Cannot read {path.name}: {exc}")
            path, self.subs = None, []
        self.sub_file, self.sub_delay, self._sub_text = path, 0, None
        self.player.setActiveSubtitleTrack(choice if isinstance(choice, int) else -1)
        self.video.videoSink().setSubtitleText("")
        self._render_subs(self.player.position())
        self._rebuild_track_menus()

    @staticmethod
    def _track_label(index: int, meta: QMediaMetaData) -> str:
        parts = [meta.stringValue(QMediaMetaData.Key.Title), meta.stringValue(QMediaMetaData.Key.Language)]
        return f"{index + 1}: " + (" - ".join(p for p in parts if p) or "Track")

    def _render_subs(self, pos: int) -> None:
        if not self.subs:
            return
        pos -= self.sub_delay
        text = ""
        i = bisect.bisect_right(self.subs, pos, key=lambda cue: cue[0]) - 1
        if i >= 0 and pos <= self.subs[i][1]:
            text = self.subs[i][2]
        if text != self._sub_text:
            self._sub_text = text
            self.video.videoSink().setSubtitleText(text)  # QVideoWidget draws it, fullscreen included

    def change_sub_delay(self, ms: int) -> None:
        if not self.subs:  # Qt cannot shift embedded tracks
            self.status.setText("Subtitle delay needs an external subtitle file")
            return
        self.sub_delay += ms
        self.status.setText(f"Subtitle delay: {self.sub_delay / 1000:+.2f} s")
        self._render_subs(self.player.position())

    def cycle_subtitles(self) -> None:
        """V: next of off, embedded tracks and external files."""
        options = self._sub_options()
        if len(options) > 1:
            choices = [choice for choice, _ in options]
            current = self._sub_choice()
            choice, label = options[(choices.index(current) + 1) % len(options) if current in choices else 0]
            self._select_sub(choice)
            self.status.setText(f"Subtitles: {label}")

    def _in_background(self, work, done) -> None:
        def run() -> None:
            try:
                result = work()
            except Exception as exc:  # providers raise many types; report it, never kill the player
                log.warning("Background work failed", exc_info=True)
                result = exc
            self._bg_done.emit(done, result)

        threading.Thread(target=run, daemon=True).start()

    def search_subtitles(self) -> None:
        path = self.local
        if path is None or not self.player.hasVideo():
            self.status.setText("Subtitles are downloaded for local video files")
            return
        langs, ok = QInputDialog.getText(
            self, "Download subtitles", "Languages (e.g. en, el, pt-BR):", text=self.settings.value("subtitle_languages", "en")
        )
        if not ok or not langs.strip():
            return
        self.settings.setValue("subtitle_languages", langs.strip())
        self.status.setText("Searching subtitles…")

        def find():
            import subliminal  # heavy import, only when asked
            from babelfish import Language

            if not subliminal.region.is_configured:
                subliminal.region.configure("dogpile.cache.memory")
            video = subliminal.refine(subliminal.scan_video(str(path)), refiners=("hash",))
            languages = {Language.fromietf(code.strip()) for code in langs.split(",") if code.strip()}
            found = subliminal.list_subtitles({video}, languages)[video]
            return video, sorted(found, key=lambda s: subliminal.compute_score(s, video), reverse=True)

        self._in_background(find, lambda result: self._on_subtitles_found(path, result))

    def _on_subtitles_found(self, path: Path, result) -> None:
        if path != self.current:
            return
        if isinstance(result, Exception):
            self.status.setText(f"Subtitle search failed: {result}")
            return
        video, found = result
        if not found:
            self.status.setText("No subtitles found")
            return
        found = found[:40]
        picked = self._pick_subtitles(found)
        if not picked:
            return
        self.status.setText(f"Downloading {len(picked)} subtitle file(s)…")

        def fetch():
            import subliminal

            subliminal.download_subtitles(picked)
            saved = []
            for sub in picked:
                if sub.content and sub.is_valid():  # one bad file must not cost the others
                    target = unused_path(Path(sub.get_path(video)))
                    target.write_text(sub.text, encoding="utf-8")
                    saved.append(target)
            if not saved:
                raise ValueError("the providers sent no usable file")
            return saved

        self._in_background(fetch, lambda result: self._on_subtitle_saved(path, result))

    def _pick_subtitles(self, found: list) -> list:
        """Tick-box list of matches, best first; returns the ticked ones."""
        dlg = QDialog(self)
        dlg.setWindowTitle("Download subtitles")
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("Best matches first. Tick every file to download:"))
        lst = QListWidget()
        lst.setAccessibleName("Subtitle matches")
        for i, s in enumerate(found):
            item = QListWidgetItem(f"{i + 1}. [{s.language}] {s.info or s.id}  ({s.provider_name})")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if i == 0 else Qt.CheckState.Unchecked)
            lst.addItem(item)
        lst.setCurrentRow(0)
        lay.addWidget(lst)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Download")
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        dlg.resize(640, 420)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return []
        return [s for i, s in enumerate(found) if lst.item(i).checkState() == Qt.CheckState.Checked]

    def _on_subtitle_saved(self, path: Path, result) -> None:
        if isinstance(result, Exception):
            self.status.setText(f"Subtitle download failed: {result}")
            return
        if path != self.current:
            return
        first = result[0]  # the best ticked match plays; the rest are in the Subs menu
        self.sub_files = subtitle_files(path)
        self._select_sub(first)
        more = f" (+{len(result) - 1} more saved)" if len(result) > 1 else ""
        self.status.setText(f"{self.title} | subtitles: {first.name}{more} (V switches)")

    # ----------------------------------------------------------- player events
    def _on_duration(self, duration: int) -> None:
        self.seek.setRange(0, duration)
        if RESUME_MIN_MS < self._pending_resume < duration - RESUME_MIN_MS:
            self.player.setPosition(self._pending_resume)
            self.status.setText(f"Resumed at {format_time(self._pending_resume)}")
        self._pending_resume = 0

    def _on_position(self, pos: int) -> None:
        if not self.seek.isSliderDown():
            self.seek.setValue(pos)
        self.time_label.setText(f"{format_time(pos)} / {format_time(self.player.duration())}")
        self._render_lyrics(pos)
        self._render_subs(pos)

    def _on_state(self, state: QMediaPlayer.PlaybackState) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setIcon(self._icon("pause" if playing else "play"))
        self.play_btn.setText("Pause" if playing else "Play")

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if self._loading and status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            self._loading = False
            self.status.setText(self.title)  # stream connected: drop the "Loading ..." line
            self._update_view()
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._taps is not None:
            self.status.setText(f"Song ended with {len(self.lyrics) - len(self._taps)} lines left (Left: go back, Esc: cancel)")
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self.local is not None:
                self.settings.remove(self._resume_key(self.local))
            if self.loop_mode == 1:
                self.player.setPosition(0)
                self.player.play()
            else:
                self.play_next()
        elif status == QMediaPlayer.MediaStatus.LoadedMedia:
            untimed = not self.lyrics or self.lyrics[0][0] < 0
            if self.local is not None and untimed and self._taps is None and not self.player.hasVideo():
                self._fetch_lyrics(self.local)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._show_error(self.player.errorString() or str(self.current))

    def _show_error(self, message: str) -> None:
        """Failure on the media area too: in TC or fullscreen the status line is easy to miss."""
        self._error = f"Cannot play: {message}"
        log.error("Cannot play: %s", message)
        self.status.setText(self._error)
        self._update_view()

    def _update_view(self) -> None:
        # a stream can fail after its first frames; while loading, the old channel's last frame must not show
        video = self.player.hasVideo() and not self._error and not self._loading
        self.video_box.setVisible(video)
        self.art_page.setVisible(not video)
        if video:
            return
        if self._loading and not self._error:
            self.art.setText(f"<h2>Loading {html.escape(self.title)}…</h2><p>{html.escape(str(self.current))}</p>")
            return
        meta = self.player.metaData()
        cover = meta.value(QMediaMetaData.Key.CoverArtImage) or meta.value(QMediaMetaData.Key.ThumbnailImage)
        if self._error:
            hint = "Press N for the next entry." if len(self.playlist) > 1 else ""
            self.art.setText(
                f"<h2>{html.escape(self.title)}</h2><p style='color:{ERROR}'>{html.escape(self._error)}</p><p>{hint}</p>"
            )
        elif isinstance(cover, QImage) and not cover.isNull():
            pix = QPixmap.fromImage(cover)
            self.art.setPixmap(pix.scaled(self.art.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            title = meta.stringValue(QMediaMetaData.Key.Title) or (self.local.stem if self.local else self.title)
            artist = meta.stringValue(QMediaMetaData.Key.ContributingArtist) or meta.stringValue(QMediaMetaData.Key.AlbumArtist)
            album = meta.stringValue(QMediaMetaData.Key.AlbumTitle)
            self.art.setText(
                f"<p style='font-size:20pt; font-weight:600'>{title}</p><p style='color:{AHEAD}'>{artist}</p>"
                f"<p style='color:{SUNG}'><i>{album}</i></p>"
            )

    # --------------------------------------------------------------- keyboard
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        # The playlist filter and the guide window need their own keys.
        # Hidden (another tab of a host app) or typing in any text/number box: the keys are not ours.
        typing = isinstance(QApplication.focusWidget(), TEXT_INPUTS) or bool(self.guide and self.guide.isActiveWindow())
        if event.type() == QEvent.Type.KeyPress and self.isVisible() and not typing and QApplication.activePopupWidget() is None and QApplication.activeModalWidget() is None:
            return self.handle_key(event)
        if event.type() == QEvent.Type.Resize and obj is self.art and not self.art.pixmap().isNull():
            self._update_view()  # rescale the cover to the new size
        if event.type() == QEvent.Type.Resize and obj is self.video_box:
            self._place_video()
        if event.type() == QEvent.Type.MouseButtonDblClick and isinstance(obj, QWidget) and any(
            obj is w or w.isAncestorOf(obj) for w in (self.video_box, self.art_page)
        ):
            self.toggle_fullscreen()
            return True
        # Not over the lyrics: there the wheel scrolls.
        if event.type() == QEvent.Type.Wheel and isinstance(obj, QWidget) and any(
            obj is w or w.isAncestorOf(obj) for w in (self.video_box, self.art)
        ):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier and obj is not self.art:
                self.change_zoom(1 if event.angleDelta().y() > 0 else -1)
            else:
                self.volume.setValue(self.volume.value() + round(event.angleDelta().y() / 24))  # one notch (120) = 5
            return True
        return False

    def handle_key(self, event: QKeyEvent) -> bool:
        k, mods = Qt.Key, event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        key = event.key()
        big = 60_000 if ctrl else 30_000 if shift else 5_000
        actions = {
            k.Key_Space: self.toggle_play,
            k.Key_K: self.toggle_play,
            k.Key_MediaPlay: self.toggle_play,
            k.Key_MediaTogglePlayPause: self.toggle_play,
            k.Key_Right: lambda: self.seek_by(big),
            k.Key_Left: lambda: self.seek_by(-big),
            k.Key_Up: lambda: self.volume.setValue(self.volume.value() + 5),
            k.Key_Down: lambda: self.volume.setValue(self.volume.value() - 5),
            k.Key_M: self.toggle_mute,
            k.Key_F: self.toggle_fullscreen,
            k.Key_Return: self.toggle_fullscreen,
            k.Key_Enter: self.toggle_fullscreen,
            k.Key_N: self.play_next,
            k.Key_PageDown: self.play_next,
            k.Key_MediaNext: self.play_next,
            k.Key_P: self.play_previous,
            k.Key_PageUp: self.play_previous,
            k.Key_MediaPrevious: self.play_previous,
            k.Key_S: self.snapshot if ctrl else self.player.stop,
            k.Key_MediaStop: self.player.stop,
            k.Key_Comma: lambda: self.frame_step(-1),
            k.Key_Period: lambda: self.frame_step(1),
            k.Key_BracketLeft: lambda: self.change_speed(-1),
            k.Key_BracketRight: lambda: self.change_speed(1),
            k.Key_Backspace: lambda: self.speed.setCurrentIndex(SPEEDS.index(1.0)),
            k.Key_L: self.toggle_playlist if ctrl else self.cycle_loop,
            k.Key_H: self.shuffle_btn.toggle,
            k.Key_A: (lambda: self.audio_btn.showMenu()) if ctrl else self.cycle_aspect,
            k.Key_V: self.search_subtitles if ctrl else self.cycle_subtitles,
            k.Key_Plus: lambda: self.change_zoom(1),
            k.Key_Equal: lambda: self.change_zoom(1),  # + without Shift on most layouts
            k.Key_Minus: lambda: self.change_zoom(-1),
            k.Key_Z: self.undo_identify if ctrl else lambda: self.change_sub_delay(-250),
            k.Key_X: lambda: self.change_sub_delay(250),
            k.Key_I: self.show_info,
            k.Key_Y: self.search_lyrics,
            k.Key_W: self.identify_song,
            k.Key_T: lambda: event.isAutoRepeat() or self.sync_lyrics(),  # a held key is one tap
            k.Key_O: self.open_dialog if ctrl else None,
            k.Key_U: self.open_url if ctrl else None,
            k.Key_G: self.show_guide,
            k.Key_Home: lambda: self.player.setPosition(0),
            k.Key_End: lambda: self.player.setPosition(max(0, self.player.duration() - 1000)),
            k.Key_Escape: self.escape,
            k.Key_Delete: self.delete_current,
        }
        if k.Key_0 <= key <= k.Key_9 and not ctrl:  # 0-9 jump to 0%..90%
            self.player.setPosition(self.player.duration() * (key - k.Key_0) // 10)
            return True
        action = actions.get(key)
        if action is None:
            return False
        action()
        return True

    def escape(self) -> None:
        if self._taps is not None:
            self._show_lyrics(self.lyrics)
            self.status.setText("Sync cancelled")
        elif self.video_box.isFullScreen() or self.art_page.isFullScreen():
            self.toggle_fullscreen()
        elif self.parent_hwnd:
            notify_parent_close(self.parent_hwnd)
        else:
            self.close()

    # ------------------------------------------------------------ TC & drops
    def handle_tc_command(self, command: int, parameter: int) -> None:
        """Total Commander ListSendCommand; nothing to copy/select in a media player."""

    def handle_tc_resize(self, width: int, height: int) -> None:
        if self.parent_hwnd:
            sync_embedded_geometry(self, self.parent_hwnd, width, height)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if urls:
            self.load_file(urls[0])

    # ------------------------------------------------------------ persistence
    @staticmethod
    def _resume_key(path: Path) -> str:
        # QSettings treats / and \ in keys as group separators, so key by a hash of the path.
        return "resume/" + hashlib.sha1(str(path).lower().encode()).hexdigest()

    def _save_position(self) -> None:
        if self.local is None:
            return
        pos, dur = self.player.position(), self.player.duration()
        key = self._resume_key(self.local)
        if RESUME_MIN_MS < pos < dur - RESUME_MIN_MS:
            self.settings.setValue(key, pos)
        else:
            self.settings.remove(key)

    def _save_state(self) -> None:
        self._save_position()
        self.settings.setValue("volume", self.volume.value())
        self.settings.setValue("playlist_visible", self.playlist_panel.isVisible())
        self.settings.setValue("auto_fetch_extras", self.auto_fetch.isChecked())
        self.settings.sync()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_state()
        self.player.stop()
        if self.guide:
            self.guide.close()
        super().closeEvent(event)
