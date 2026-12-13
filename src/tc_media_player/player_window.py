"""Video/audio player widget: Qt Multimedia (FFmpeg backend) + controls, playlist and shortcuts."""

from __future__ import annotations

import bisect
import glob
import hashlib
import html
import json
import random
import re
from datetime import datetime
from pathlib import Path

import mutagen
from mutagen.id3 import USLT
from PyQt6.QtCore import QEvent, QObject, QSettings, QStandardPaths, Qt, QTimer, QUrl, QUrlQuery
from PyQt6.QtGui import QAction, QImage, QKeyEvent, QPixmap
from PyQt6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QInputDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStyle,
    QTextBrowser,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from tc_media_player import APP_NAME, MEDIA_EXTENSIONS
from tc_media_player.win32_embed import embed_widget_into_hwnd, is_valid_hwnd, notify_parent_close, sync_embedded_geometry

SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0, 4.0)
LOOP_MODES = ("Loop: off", "Loop: one", "Loop: all")
ASPECT_MODES = (
    Qt.AspectRatioMode.KeepAspectRatio,
    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
    Qt.AspectRatioMode.IgnoreAspectRatio,
)
RESUME_MIN_MS = 10_000
LYRICS_API = "https://lrclib.net/api/search"
LRC_TAG = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
SUB_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d+)")
SUB_EXTENSIONS = ("srt", "ass", "ssa")
LRC_META = re.compile(r"^\[[a-zA-Z]+:.*\]$")  # [ar:Artist], [offset:..] header lines


def format_time(ms: int) -> str:
    seconds = max(0, ms) // 1000
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def folder_playlist(path: Path) -> list[Path]:
    """All media files next to `path`, sorted by name; `path` itself always included."""
    files = [p for p in path.parent.iterdir() if p.is_file() and p.suffix[1:].lower() in MEDIA_EXTENSIONS]
    if path not in files:
        files.append(path)
    return sorted(files, key=lambda p: p.name.lower())


def read_text(path: Path) -> str:
    """Sidecar text files: UTF-8 if valid, else the common Windows legacy encoding."""
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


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


def save_tag_lyrics(path: Path, text: str) -> bool:
    """Store lyrics in the file's own tags unless it already has some. Raises on unsupported/unwritable files."""
    if tag_lyrics(path):
        return False
    audio = mutagen.File(path)
    if audio is None:
        raise ValueError("unsupported tag format")
    had_tags = audio.tags is not None
    if not had_tags:
        audio.add_tags()
    tags = audio.tags
    if hasattr(tags, "getall"):  # ID3: LRC text in USLT keeps the timing for players (and us) that read it
        tags.add(USLT(encoding=3, lang="eng", desc="", text=text))
        # Keep an existing v2.4 tag; otherwise v2.3, the version Windows Explorer reads.
        audio.save(v2_version=4 if had_tags and tags.version >= (2, 4, 0) else 3)
        return True
    key = {"MP4Tags": "\u00a9lyr", "ASFTags": "WM/Lyrics", "APEv2": "Lyrics"}.get(type(tags).__name__, "LYRICS")
    tags[key] = text
    audio.save()
    return True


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
    def __init__(self, parent_hwnd: int = 0) -> None:
        super().__init__()
        self.parent_hwnd = parent_hwnd
        self.settings = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, APP_NAME, APP_NAME)
        self.current: Path | None = None
        self.playlist: list[Path] = []
        self.loop_mode = 0
        self.aspect_index = 0
        self._pending_resume = 0
        self.lyrics: list[tuple[int, str]] = []
        self.subs: list[tuple[int, int, str]] = []
        self.subs_on = True
        self._sub_text: str | None = None
        self._lyric_index: int | None = None
        self.net = QNetworkAccessManager(self)

        self.setWindowTitle(APP_NAME)
        self.resize(960, 600)
        self.setAcceptDrops(True)
        self.setStyleSheet("#artPage, QLabel#art, QTextBrowser#lyrics { background: #111; color: #ddd; border: none; }")

        self.audio = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.video = QVideoWidget()
        self.player.setVideoOutput(self.video)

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
        box.addWidget(self.video)
        box.addWidget(self.art_page)

        self.playlist_view = QListWidget()
        self.playlist_view.itemActivated.connect(lambda item: self.load_file(self.playlist[self.playlist_view.row(item)]))
        self.playlist_view.setVisible(bool(self.settings.value("playlist_visible", False, bool)))
        splitter = QSplitter()
        splitter.addWidget(media)
        splitter.addWidget(self.playlist_view)
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([700, 250])

        self.seek = SeekSlider(Qt.Orientation.Horizontal)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.time_label = QLabel("0:00 / 0:00")

        self.status = QLabel()
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        sp = QStyle.StandardPixmap
        self.play_btn = self._button(sp.SP_MediaPlay, "Play/Pause (Space)", self.toggle_play)
        self.mute_btn = self._button(sp.SP_MediaVolume, "Mute (M)", self.toggle_mute)
        self.loop_btn = self._button(None, "Loop mode (L)", self.cycle_loop, LOOP_MODES[0])
        self.shuffle_btn = self._button(None, "Shuffle (H)", None, "Shuffle")
        self.shuffle_btn.setCheckable(True)
        self.audio_btn = self._button(None, "Audio track (Ctrl+A)", None, "Audio")
        self.sub_btn = self._button(None, "Subtitles (V)", None, "Subs")
        for btn in (self.audio_btn, self.sub_btn):
            btn.setMenu(QMenu(btn))
            btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

        self.speed = QComboBox(focusPolicy=Qt.FocusPolicy.NoFocus, toolTip="Speed ([ / ] / Backspace)")
        self.speed.addItems([f"{s:g}x" for s in SPEEDS])
        self.speed.setCurrentIndex(SPEEDS.index(1.0))
        self.speed.currentIndexChanged.connect(lambda i: self.player.setPlaybackRate(SPEEDS[i]))

        self.volume = QSlider(Qt.Orientation.Horizontal, maximumWidth=110, focusPolicy=Qt.FocusPolicy.NoFocus)
        self.volume.setRange(0, 100)
        self.volume.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        self.volume.setValue(int(self.settings.value("volume", 80)))
        self.seek.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        controls = QToolBar()  # overflows into a » menu, so the row never blocks shrinking the window
        for w in (
            self._button(sp.SP_MediaSkipBackward, "Previous (P / PgUp)", self.play_previous),
            self.play_btn,
            self._button(sp.SP_MediaStop, "Stop (S)", self.player.stop),
            self._button(sp.SP_MediaSkipForward, "Next (N / PgDn)", self.play_next),
            self.loop_btn,
            self.shuffle_btn,
            self.speed,
            self.audio_btn,
            self.sub_btn,
            self._button(None, "Search lyrics (Y)", self.search_lyrics, "Lyrics"),
            self._button(None, "Save frame as PNG (Ctrl+S)", self.snapshot, "Snapshot"),
            self._button(None, "Media info (I)", self.show_info, "Info"),
            self._button(None, "Playlist (Ctrl+L)", self.toggle_playlist, "Playlist"),
            self._button(None, "Fullscreen (F / Enter / double-click)", self.toggle_fullscreen, "Full"),
            self._button(sp.SP_DialogOpenButton, "Open file (Ctrl+O)", self.open_dialog),
        ):
            controls.addWidget(w)
        controls.addWidget(self.status)
        controls.addWidget(self.mute_btn)
        controls.addWidget(self.volume)

        seek_row = QHBoxLayout()
        seek_row.addWidget(self.seek, 1)
        seek_row.addWidget(self.time_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(splitter, 1)
        layout.addLayout(seek_row)
        layout.addWidget(controls)

        self.player.durationChanged.connect(self._on_duration)
        self.player.positionChanged.connect(self._on_position)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.errorOccurred.connect(lambda _e, msg: self.status.setText(f"Error: {msg}"))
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

    def _button(self, icon, tip: str, slot, text: str = "") -> QToolButton:
        btn = QToolButton(toolTip=tip, text=text, focusPolicy=Qt.FocusPolicy.NoFocus, autoRaise=True)
        if icon is not None:
            btn.setIcon(self.style().standardIcon(icon))
        if slot is not None:
            btn.clicked.connect(slot)
        return btn

    # ---------------------------------------------------------------- loading
    def load_file(self, path: str | Path) -> None:
        path = Path(path)
        if not path.is_file():
            self.status.setText(f"Not found: {path}")
            return
        self._save_position()
        self.current = path
        if path not in self.playlist:
            self.playlist = folder_playlist(path)
            self.playlist_view.clear()
            self.playlist_view.addItems([p.name for p in self.playlist])
        self.playlist_view.setCurrentRow(self.playlist.index(path))
        self.setWindowTitle(f"{path.name} - {APP_NAME}")
        self.status.setText(path.name)
        self._pending_resume = int(self.settings.value(self._resume_key(path), 0))
        local = next((p for p in (path.with_suffix(".lrc"), path.with_suffix(".txt")) if p.is_file()), None)
        # Own .lrc/.txt first (it may be a deliberate pick), then the song's tags; online search comes later.
        text = read_text(local) if local else tag_lyrics(path)
        self._show_lyrics(parse_lyrics(text) if text else [])
        # "Movie.srt" first, then variants like "Movie.en.srt"
        subs = sorted(
            (p for ext in SUB_EXTENSIONS for p in path.parent.glob(f"{glob.escape(path.stem)}*.{ext}")),
            key=lambda p: (p.stem != path.stem, p.name.lower()),
        )
        self.subs, self._sub_text = (parse_subtitles(read_text(subs[0])) if subs else []), None
        self.video.videoSink().setSubtitleText("")
        if subs:
            self.status.setText(f"{path.name} | subtitles: {subs[0].name} (V toggles)")
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.player.play()

    def open_dialog(self) -> None:
        exts = " ".join(f"*.{e}" for e in MEDIA_EXTENSIONS)
        start = str(self.current.parent) if self.current else ""
        name, _ = QFileDialog.getOpenFileName(self, "Open media", start, f"Media ({exts});;All files (*)")
        if name:
            self.load_file(name)

    def _step(self, delta: int) -> Path | None:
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
            self.load_file(target)

    def play_previous(self) -> None:
        if self.player.position() > 3000:  # like most players: first press restarts the track
            self.player.setPosition(0)
        elif target := self._step(-1):
            self.load_file(target)

    # --------------------------------------------------------------- controls
    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def toggle_mute(self) -> None:
        self.audio.setMuted(not self.audio.isMuted())
        sp = QStyle.StandardPixmap
        self.mute_btn.setIcon(self.style().standardIcon(sp.SP_MediaVolumeMuted if self.audio.isMuted() else sp.SP_MediaVolume))

    def cycle_loop(self) -> None:
        self.loop_mode = (self.loop_mode + 1) % len(LOOP_MODES)
        self.loop_btn.setText(LOOP_MODES[self.loop_mode])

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
        self.playlist_view.setVisible(not self.playlist_view.isVisible())

    def toggle_fullscreen(self) -> None:
        if self.video.isFullScreen():
            self.video.setFullScreen(False)
        elif self.art_page.isFullScreen():
            self.art_page.setWindowFlags(Qt.WindowType.Widget)
            self.art_page.showNormal()
        elif self.player.hasVideo():
            self.video.setFullScreen(True)
        else:
            self.art_page.setWindowFlags(Qt.WindowType.Window)
            self.art_page.showFullScreen()

    # ----------------------------------------------------------------- lyrics
    def _show_lyrics(self, lines: list[tuple[int, str]]) -> None:
        self.lyrics, self._lyric_index = lines, None
        self.lyrics_view.setVisible(bool(lines))
        if lines and lines[0][0] < 0:
            self.lyrics_view.setHtml("<div align=center>" + "<br>".join(html.escape(t) for _, t in lines) + "</div>")
        else:
            self._render_lyrics(self.player.position())

    def _render_lyrics(self, pos: int) -> None:
        if not self.lyrics or self.lyrics[0][0] < 0:
            return
        i = bisect.bisect_right(self.lyrics, pos, key=lambda line: line[0]) - 1
        if i == self._lyric_index:
            return
        self._lyric_index = i
        rows = []
        for j in range(max(0, i - 4), min(len(self.lyrics), i + 6)):
            text = html.escape(self.lyrics[j][1]) or "&nbsp;"
            rows.append(f"<p style='font-size:18pt; color:#fff'><b>{text}</b></p>" if j == i else f"<p style='color:#888'>{text}</p>")
        self.lyrics_view.setHtml("<div align=center>" + "".join(rows) + "</div>")

    def _song_names(self, path: Path) -> tuple[str, str]:
        meta = self.player.metaData()
        title = meta.stringValue(QMediaMetaData.Key.Title)
        artist = meta.stringValue(QMediaMetaData.Key.ContributingArtist) or meta.stringValue(QMediaMetaData.Key.AlbumArtist)
        if not title:  # "Artist - Title.mp3"
            artist, _, title = path.stem.rpartition(" - ")
        return artist.strip(), title.strip()

    def _lyrics_message(self, text: str) -> None:
        self.lyrics_view.setHtml(f"<div align=center style='color:#888'>{html.escape(text)}</div>")
        self.lyrics_view.show()

    def search_lyrics(self) -> None:
        if self.current is None:
            return
        if self.player.hasVideo():
            self.status.setText("Lyrics are shown for audio files")
            return
        artist, title = self._song_names(self.current)
        text, ok = QInputDialog.getText(self, "Search lyrics", "Artist - Title:", text=f"{artist} - {title}" if artist else title)
        if ok and text.strip():
            self._fetch_lyrics(self.current, text.strip())

    def _fetch_lyrics(self, path: Path, free_text: str = "") -> None:
        query = QUrlQuery()
        if free_text:
            query.addQueryItem("q", free_text)
        else:
            artist, title = self._song_names(path)
            query.addQueryItem("track_name", title)
            if artist:
                query.addQueryItem("artist_name", artist)
        self._lyrics_message("Searching lyrics…")
        url = QUrl(LYRICS_API)
        url.setQuery(query)
        request = QNetworkRequest(url)
        request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, APP_NAME)
        reply = self.net.get(request)
        reply.finished.connect(lambda: self._on_lyrics_reply(reply, path, bool(free_text)))

    def _on_lyrics_reply(self, reply: QNetworkReply, path: Path, manual: bool = False) -> None:
        reply.deleteLater()
        if path != self.current or (self.lyrics and not manual):
            return
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self._lyrics_message(f"Lyrics search failed: {reply.errorString()}")
            return
        try:
            results = json.loads(bytes(reply.readAll()))
        except ValueError:
            results = None
        text = pick_lyrics(results, self.player.duration() / 1000)
        if not text:
            self._lyrics_message("No lyrics found. Press Y (or the Lyrics button) to search by other words.")
            return
        self._show_lyrics(parse_lyrics(text))
        problems = []
        try:  # cache next to the song; "x" never overwrites a user's file
            with path.with_suffix(".lrc").open("x", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as exc:
            problems.append(f".lrc not saved ({exc})")
        try:
            save_tag_lyrics(path, text)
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
        target = folder / f"{self.current.stem}_{stamp}_{datetime.now():%H%M%S}.png"
        ok = image.save(str(target))
        self.status.setText(f"Saved {target}" if ok else f"Could not save {target}")

    def show_info(self) -> None:
        meta = self.player.metaData()
        # Not meta.keys(): PyQt6 crashes converting that list, so walk the enum instead.
        lines = [f"<b>{k.name}</b>: {html.escape(meta.stringValue(k))}" for k in QMediaMetaData.Key if meta.stringValue(k)]
        lines.insert(0, f"<b>File</b>: {self.current}")
        QMessageBox.information(self, "Media info", "<br>".join(lines))

    def _rebuild_track_menus(self) -> None:
        for btn, tracks, active, setter, allow_off in (
            (self.audio_btn, self.player.audioTracks(), self.player.activeAudioTrack(), self.player.setActiveAudioTrack, False),
            (self.sub_btn, self.player.subtitleTracks(), self.player.activeSubtitleTrack(), self.player.setActiveSubtitleTrack, True),
        ):
            menu = btn.menu()
            menu.clear()
            options = ([(-1, "Off")] if allow_off else []) + [
                (i, self._track_label(i, t)) for i, t in enumerate(tracks)
            ]
            for i, label in options:
                action = QAction(label, menu, checkable=True, checked=i == active)
                action.triggered.connect(lambda _=False, i=i, setter=setter: (setter(i), self._rebuild_track_menus()))
                menu.addAction(action)
            btn.setEnabled(bool(tracks))

    @staticmethod
    def _track_label(index: int, meta: QMediaMetaData) -> str:
        parts = [meta.stringValue(QMediaMetaData.Key.Title), meta.stringValue(QMediaMetaData.Key.Language)]
        return f"{index + 1}: " + (" - ".join(p for p in parts if p) or "Track")

    def _render_subs(self, pos: int) -> None:
        if not self.subs:
            return
        text = ""
        if self.subs_on:
            i = bisect.bisect_right(self.subs, pos, key=lambda cue: cue[0]) - 1
            if i >= 0 and pos <= self.subs[i][1]:
                text = self.subs[i][2]
        if text != self._sub_text:
            self._sub_text = text
            self.video.videoSink().setSubtitleText(text)  # QVideoWidget draws it, fullscreen included

    def cycle_subtitles(self) -> None:
        if self.subs:  # an external file wins over embedded tracks
            self.subs_on = not self.subs_on
            self.status.setText(f"Subtitles {'on' if self.subs_on else 'off'}")
            self._render_subs(self.player.position())
            return
        count = len(self.player.subtitleTracks())
        if count:
            nxt = self.player.activeSubtitleTrack() + 1
            self.player.setActiveSubtitleTrack(nxt if nxt < count else -1)
            self._rebuild_track_menus()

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
        sp = QStyle.StandardPixmap
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setIcon(self.style().standardIcon(sp.SP_MediaPause if playing else sp.SP_MediaPlay))

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self.current is not None:
                self.settings.remove(self._resume_key(self.current))
            if self.loop_mode == 1:
                self.player.setPosition(0)
                self.player.play()
            else:
                self.play_next()
        elif status == QMediaPlayer.MediaStatus.LoadedMedia:
            if self.current is not None and not self.lyrics and not self.player.hasVideo():
                self._fetch_lyrics(self.current)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self.status.setText(f"Cannot play: {self.player.errorString() or self.current}")

    def _update_view(self) -> None:
        self.video.setVisible(self.player.hasVideo())
        self.art_page.setVisible(not self.player.hasVideo())
        if self.player.hasVideo():
            return
        meta = self.player.metaData()
        cover = meta.value(QMediaMetaData.Key.CoverArtImage) or meta.value(QMediaMetaData.Key.ThumbnailImage)
        if isinstance(cover, QImage) and not cover.isNull():
            pix = QPixmap.fromImage(cover)
            self.art.setPixmap(pix.scaled(self.art.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            title = meta.stringValue(QMediaMetaData.Key.Title) or (self.current.stem if self.current else "")
            artist = meta.stringValue(QMediaMetaData.Key.ContributingArtist) or meta.stringValue(QMediaMetaData.Key.AlbumArtist)
            album = meta.stringValue(QMediaMetaData.Key.AlbumTitle)
            self.art.setText(f"<h2>{title}</h2><p>{artist}</p><p><i>{album}</i></p>")

    # --------------------------------------------------------------- keyboard
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and QApplication.activePopupWidget() is None and QApplication.activeModalWidget() is None:
            return self.handle_key(event)
        if event.type() == QEvent.Type.Resize and obj is self.art and not self.art.pixmap().isNull():
            self._update_view()  # rescale the cover to the new size
        if event.type() == QEvent.Type.MouseButtonDblClick and isinstance(obj, QWidget) and any(
            obj is w or w.isAncestorOf(obj) for w in (self.video, self.art_page)
        ):
            self.toggle_fullscreen()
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
            k.Key_V: self.cycle_subtitles,
            k.Key_I: self.show_info,
            k.Key_Y: self.search_lyrics,
            k.Key_O: self.open_dialog if ctrl else None,
            k.Key_Home: lambda: self.player.setPosition(0),
            k.Key_End: lambda: self.player.setPosition(max(0, self.player.duration() - 1000)),
            k.Key_Escape: self.escape,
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
        if self.video.isFullScreen() or self.art_page.isFullScreen():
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
        if self.current is None:
            return
        pos, dur = self.player.position(), self.player.duration()
        key = self._resume_key(self.current)
        if RESUME_MIN_MS < pos < dur - RESUME_MIN_MS:
            self.settings.setValue(key, pos)
        else:
            self.settings.remove(key)

    def _save_state(self) -> None:
        self._save_position()
        self.settings.setValue("volume", self.volume.value())
        self.settings.setValue("playlist_visible", self.playlist_view.isVisible())
        self.settings.sync()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_state()
        self.player.stop()
        super().closeEvent(event)
