"""TV guide (EPG) from the XMLTV files an M3U list names in its header: a channels x time grid."""

from __future__ import annotations

import gzip
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtNetwork import QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import QLabel, QLineEdit, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

SLOT = timedelta(minutes=30)
SLOTS = 12  # 6 hours
HEADER_URLS = re.compile(r'(?:x-tvg-url|url-tvg)="([^"]*)"')


def _plain(text: str) -> str:
    """Lower case without accents, so "σκαι" finds "Σκάι"."""
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(c))


def m3u_epg_urls(text: str) -> list[str]:
    """XMLTV URLs from the `#EXTM3U x-tvg-url="a, b"` header line."""
    header = next((line for line in text.splitlines() if line.startswith("#EXTM3U")), "")
    # dict: lists often name one guide under both x-tvg-url and url-tvg; download it once
    return list(dict.fromkeys(u.strip() for match in HEADER_URLS.findall(header) for u in match.split(",") if u.strip()))


def pick_epg_urls(urls: list[str], countries: set[str]) -> list[str]:
    """The guide files worth downloading for channels of these countries (tvg-country codes)."""
    if len(urls) <= 3:
        return urls
    # shortcut: matches epgshare-style names (epg_ripper_GR1.xml.gz) by country code; lists with other naming
    # and many files get no guide; upgrade to a per-list mapping if such lists turn up.
    return [u for u in urls if any(re.search(rf"_{re.escape(c)}\d*\.xml", u, re.IGNORECASE) for c in countries if c)]


def _xmltv_time(value: str) -> datetime | None:
    try:
        return datetime.strptime(value.strip(), "%Y%m%d%H%M%S %z")
    except ValueError:
        return None


def parse_xmltv(data: bytes, ids: set[str], start: datetime, end: datetime) -> dict[str, list[tuple[datetime, datetime, str]]]:
    """Programmes of `ids` overlapping [start, end) as `{channel: [(start, stop, title)]}`; gzip or plain XML."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    guide: dict[str, list[tuple[datetime, datetime, str]]] = {}
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return guide
    for prog in root.iter("programme"):
        channel = prog.get("channel", "")
        if channel not in ids:
            continue
        begin, stop = _xmltv_time(prog.get("start", "")), _xmltv_time(prog.get("stop", ""))
        if begin and stop and begin < end and stop > start:
            guide.setdefault(channel, []).append((begin, stop, prog.findtext("title", "").strip()))
    for programmes in guide.values():
        programmes.sort()
    return guide


class GuideWindow(QWidget):
    """Channels of the player's visible playlist rows down, 30-minute slots across; double-click plays."""

    def __init__(self, player) -> None:
        super().__init__(None, Qt.WindowType.Window)
        self.player = player
        self.programmes: dict[str, list[tuple[datetime, datetime, str]]] = {}
        self.loaded: set[str] = set()
        self.rows: list[int] = []  # playlist row of each grid row
        self._pending = 0
        self.setWindowTitle("TV guide")
        self.resize(1100, 600)
        self.info = QLabel()
        self.table = QTableWidget(editTriggers=QTableWidget.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda row, _col: self.player._play(self.player.playlist[self.rows[row]]))
        self.filter = QLineEdit(placeholderText="Filter channels by name", clearButtonEnabled=True)
        self.filter.textChanged.connect(self._apply_filter)
        layout = QVBoxLayout(self)
        layout.addWidget(self.filter)
        layout.addWidget(self.info)
        layout.addWidget(self.table)

    def open(self) -> None:
        view = self.player.playlist_view
        items = [(i, view.item(i).data(Qt.ItemDataRole.UserRole) or {}) for i in range(view.count()) if not view.item(i).isHidden()]
        self.rows = [i for i, attrs in items if attrs.get("tvg-id")]
        countries = {code.strip().upper() for _, attrs in items for code in attrs.get("tvg-country", "").split(",")}
        urls = [u for u in pick_epg_urls(self.player.epg_urls, countries) if u not in self.loaded]
        self.start = datetime.now().astimezone().replace(second=0, microsecond=0)
        self.start -= timedelta(minutes=self.start.minute % 30)
        for url in urls:
            self.loaded.add(url)
            request = QNetworkRequest(QUrl(url))
            request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, "TCMediaPlayer")
            reply = self.player.net.get(request)
            reply.finished.connect(lambda reply=reply: self._on_reply(reply))
        self._pending = len(urls)
        self.render()
        self.show()
        self.raise_()

    def _on_reply(self, reply: QNetworkReply) -> None:
        reply.deleteLater()
        self._pending -= 1
        if reply.error() == QNetworkReply.NetworkError.NoError:
            view = self.player.playlist_view
            ids = {(view.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("tvg-id") for i in range(view.count())} - {None, ""}
            # shortcut: parses on the GUI thread (~1 s for a 2 MB country file); move to a thread if it stutters.
            for channel, progs in parse_xmltv(bytes(reply.readAll()), ids, self.start - SLOT, self.start + SLOT * SLOTS).items():
                self.programmes[channel] = sorted(set(self.programmes.get(channel, []) + progs))
        self.render()

    def render(self) -> None:
        view, t = self.player.playlist_view, self.table
        t.clear()
        t.setRowCount(len(self.rows))
        t.setColumnCount(SLOTS)
        t.setHorizontalHeaderLabels([(self.start + SLOT * c).strftime("%H:%M") for c in range(SLOTS)])
        t.setVerticalHeaderLabels([view.item(r).text() for r in self.rows])
        end = self.start + SLOT * SLOTS
        for row, playlist_row in enumerate(self.rows):
            taken = -1  # programmes shorter than a slot: the first one in a slot wins
            for begin, stop, title in self.programmes.get(view.item(playlist_row).data(Qt.ItemDataRole.UserRole)["tvg-id"], []):
                first = max(0, int((begin - self.start) / SLOT))
                last = min(SLOTS, -int(-(min(stop, end) - self.start) / SLOT))  # ceil
                if first <= taken or first >= last:
                    continue
                cell = QTableWidgetItem(title)
                cell.setToolTip(f"{begin:%H:%M}-{stop:%H:%M} {title}")
                t.setItem(row, first, cell)
                if last - first > 1:
                    t.setSpan(row, first, 1, last - first)
                taken = last - 1
        shown = sum(1 for r in self.rows if view.item(r).data(Qt.ItemDataRole.UserRole)["tvg-id"] in self.programmes)
        loading = f" | loading {self._pending} guide file(s)..." if self._pending else ""
        self.info.setText(
            f"{len(self.rows)} channels with a guide ID, {shown} with programmes{loading}. "
            "Filter the playlist (e.g. a country) to choose channels; double-click to play."
        )
        self._apply_filter()

    def _apply_filter(self) -> None:
        text = _plain(self.filter.text().strip())
        for row, playlist_row in enumerate(self.rows):
            self.table.setRowHidden(row, text not in _plain(self.player.playlist_view.item(playlist_row).text()))
