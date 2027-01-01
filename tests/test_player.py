"""Offscreen tests: helpers, IPC dispatch, and real decoding of a generated WAV through Qt Multimedia."""

from __future__ import annotations

import os
import struct
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6 import sip  # noqa: E402
from PyQt6.QtCore import QCoreApplication, QSettings  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from tc_media_player import MEDIA_EXTENSIONS, PLAYLIST_EXTENSIONS, build_tc_detect_string  # noqa: E402
from tc_media_player.epg import m3u_epg_urls, parse_xmltv, pick_epg_urls  # noqa: E402
from tc_media_player.ipc_server import TcIpcServer  # noqa: E402
from tc_media_player.player_window import (  # noqa: E402
    PlayerWindow,
    folder_playlist,
    format_time,
    parse_stixoi_search,
    parse_stixoi_song,
    parse_lyrics,
    parse_m3u,
    parse_subtitles,
    pick_lyrics,
    pick_timed_lyrics,
    save_tag_lyrics,
    tag_lyrics,
    title_key,
    unused_path,
)


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path_factory.mktemp("cfg")))
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def no_online_lyrics(monkeypatch):
    fetched = []
    monkeypatch.setattr(PlayerWindow, "_fetch_lyrics", lambda self, path, free_text="": fetched.append(free_text or path))
    return fetched


@pytest.fixture(autouse=True)
def destroy_windows():
    """Each window filters all app events; about 15 left alive crash PyQt6 natively."""
    yield
    if QApplication.instance():
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, PlayerWindow):
                sip.delete(widget)


def write_wav(path: Path, seconds: float = 1.0, rate: int = 8000) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack("<h", 0) * int(seconds * rate))
    return path


def wait_until(predicate, timeout_ms: int = 5000) -> bool:
    for _ in range(timeout_ms // 50):
        if predicate():
            return True
        QTest.qWait(50)
    return predicate()


def test_format_time():
    assert format_time(0) == "0:00"
    assert format_time(65_000) == "1:05"
    assert format_time(3_725_000) == "1:02:05"


def test_detect_string_covers_all_extensions():
    detect = build_tc_detect_string()
    assert detect.count("EXT=") == len(MEDIA_EXTENSIONS) + 2 * len(PLAYLIST_EXTENSIONS)
    assert 'EXT="MKV"' in detect and 'EXT="FLAC"' in detect
    assert detect.startswith("(MULTIMEDIA & (") and detect.endswith(' | EXT="M3U" | EXT="M3U8"')
    assert len(detect) < 2048  # TC's ListGetDetectString buffer


def test_parse_m3u(tmp_path):
    text = (
        '#EXTM3U x-tvg-url="a, b"\n'
        '#EXTINF:-1 tvg-name="A, B" group-title="Greece",ERT 1 \u24c8\n'
        "https://x.example/live/1.m3u8\n"
        "#EXTVLCOPT:http-referrer=x\n"
        "rel/song.mp3\n"
        "file:///C:/Music/a%20b.flac\n"
        "\n"
        "#EXTINF:5,Plain\n"
        "rtsp://cam/feed\n"
    )
    assert parse_m3u(text, tmp_path) == [
        ("https://x.example/live/1.m3u8", "ERT 1 \u24c8", {"tvg-name": "A, B", "group-title": "Greece"}),
        (tmp_path / "rel/song.mp3", "song.mp3", {}),
        (Path("C:/Music/a b.flac"), "a b.flac", {}),
        ("rtsp://cam/feed", "Plain", {}),
    ]
    assert m3u_epg_urls(text) == ["a", "b"]
    assert m3u_epg_urls('#EXTM3U x-tvg-url="g.gz" url-tvg="g.gz"') == ["g.gz"]  # one guide named twice
    remote = parse_m3u("sub/x.ts\n/abs.ts\n", "https://h.example/lists/tv.m3u")
    assert [loc for loc, _, _ in remote] == ["https://h.example/lists/sub/x.ts", "https://h.example/abs.ts"]


def test_folder_playlist(tmp_path):
    for name in ("b.mp3", "A.mkv", "notes.txt", "c.FLAC"):
        (tmp_path / name).write_bytes(b"")
    assert [p.name for p in folder_playlist(tmp_path / "b.mp3")] == ["A.mkv", "b.mp3", "c.FLAC"]


def test_stixoi_parsing():
    search = (
        '<a class="block" href="/songs/22626"><div class="flex"><span><span class="font-medium"><mark>Αν</mark> μ΄ '
        '<mark>αγαπάς</mark></span><span class="ml-2 text-xs">· <!-- -->Αποστολάκης Σόλων · Βουγιατζής Τάσος</span>'
        '</span><span class="shrink-0 text-xs">2001</span></div></a><a href="/songs/1">menu</a>'
    )
    assert parse_stixoi_search(search) == [("/songs/22626", "Αν μ΄ αγαπάς", "Αποστολάκης Σόλων · Βουγιατζής Τάσος2001")]
    assert title_key("Αν μ΄ αγαπάς") == title_key("ΑΝ Μ' ΑΓΑΠΑΣ") != title_key("Αν εσύ μ΄ αγαπάς")
    song = (
        '<a href="/songs/9">x</a><section id="lyrics"><article>'
        '<div data-line-index="0"><span class="min-h-[1.5rem] flex-1 whitespace-pre-wrap ">Λόγια &amp; εικόνες</span></div>'
        '<div data-line-index="1"><span class="min-h-[1.5rem] flex-1 whitespace-pre-wrap "> </span></div>'
        '<div data-line-index="2"><span class="min-h-[1.5rem] flex-1 whitespace-pre-wrap ">τώρα</span></div>'
        '</article><span class="whitespace-pre-wrap">comment</span>'
    )
    assert parse_stixoi_song(song) == "Λόγια & εικόνες\n\nτώρα"
    assert parse_stixoi_song("<html>changed layout</html>") == ""


def test_greek_lyrics_search_url(app, tmp_path):
    window = PlayerWindow()
    urls = []
    window._get = lambda url, done: urls.append(url.toString())
    window._fetch_greek_lyrics(tmp_path / "x.mp3", "Αν μ αγαπάς", True)
    assert urls == ["https://stixoi.info/search?q=Αν μ αγαπάς"]


def test_unused_path_never_overwrites(tmp_path):
    first = tmp_path / "Movie.en.srt"
    assert unused_path(first) == first
    first.write_text("mine")
    (tmp_path / "Movie.en.2.srt").write_text("mine too")
    assert unused_path(first) == tmp_path / "Movie.en.3.srt"


def test_background_result_reaches_gui_thread(app):
    window = PlayerWindow()
    got = []
    window._in_background(lambda: 42, got.append)
    window._in_background(lambda: 1 / 0, got.append)
    assert wait_until(lambda: len(got) == 2)
    assert 42 in got and any(isinstance(r, ZeroDivisionError) for r in got)


def test_ipc_dispatch(app):
    ipc = TcIpcServer()
    got = []
    ipc.load_file_requested.connect(lambda p: got.append(("load", p)))
    ipc.resize_requested.connect(lambda w, h: got.append(("resize", w, h)))
    ipc.close_requested.connect(lambda: got.append(("close",)))
    for line in ('{"cmd":"LOAD_FILE","path":"C:\\\\x.mkv"}', '{"cmd":"RESIZE","width":3,"height":4}',
                 '{"cmd":"CLOSE"}', "garbage", "[1]"):
        ipc.dispatch_message(line)
    assert got == [("load", "C:\\x.mkv"), ("resize", 3, 4), ("close",)]


def test_every_key_fullscreen_and_resize(app, tmp_path):
    from PyQt6.QtCore import Qt

    k, ctrl = Qt.Key, Qt.KeyboardModifier.ControlModifier
    first = write_wav(tmp_path / "01.wav", seconds=20)
    second = write_wav(tmp_path / "02.wav", seconds=20)
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.show()
    win.load_file(first)
    assert wait_until(lambda: win.player.duration() > 19_000), win.status.text()
    calls = []
    # Dialogs and popup menus block; record that the key reached them instead.
    win.open_dialog = lambda: calls.append("open")
    win.show_info = lambda: calls.append("info")
    win.audio_btn.showMenu = lambda: calls.append("audio")
    win.snapshot = lambda: calls.append("snap")
    win.player.hasVideo = lambda: True

    def press(key, mods=Qt.KeyboardModifier.NoModifier):
        QTest.keyClick(win, key, mods)
        QTest.qWait(30)

    win.player.pause()
    press(k.Key_Space)
    assert win.player.playbackState() == win.player.PlaybackState.PlayingState
    press(k.Key_K)
    assert win.player.playbackState() == win.player.PlaybackState.PausedState
    win.player.setPosition(10_000)
    press(k.Key_Right)
    assert wait_until(lambda: win.player.position() >= 14_000)
    press(k.Key_Left)
    assert wait_until(lambda: win.player.position() <= 11_000)
    win.volume.setValue(50)
    press(k.Key_Up)
    assert win.volume.value() == 55
    press(k.Key_Down)
    assert win.volume.value() == 50
    press(k.Key_M)
    assert win.audio.isMuted() is False
    press(k.Key_M)
    assert win.audio.isMuted()
    for key in (k.Key_F, k.Key_Return, k.Key_Enter):
        press(key)
        assert wait_until(win.video_box.isFullScreen), key
        win.resize(win.width() + 10, win.height())  # relayout must not drop fullscreen
        QTest.qWait(100)
        assert win.video_box.isFullScreen(), key
        press(key)
        assert wait_until(lambda: not win.video_box.isFullScreen()), key
    press(k.Key_F)
    press(k.Key_Escape)  # leaves fullscreen, does not close
    assert wait_until(lambda: not win.video_box.isFullScreen()) and win.isVisible()
    press(k.Key_N)
    assert win.current == second
    press(k.Key_PageUp)
    assert win.current == first
    press(k.Key_PageDown)
    assert win.current == second
    press(k.Key_P)
    assert win.current == first
    press(k.Key_S)
    assert win.player.playbackState() == win.player.PlaybackState.StoppedState
    press(k.Key_BracketRight)
    assert win.player.playbackRate() == 1.25
    press(k.Key_BracketLeft)
    press(k.Key_BracketLeft)
    assert win.player.playbackRate() == 0.75
    press(k.Key_Backspace)
    assert win.player.playbackRate() == 1.0
    press(k.Key_L)
    assert win.loop_mode == 1
    visible = win.playlist_view.isVisible()
    press(k.Key_L, ctrl)
    assert win.playlist_view.isVisible() is not visible and win.loop_mode == 1
    press(k.Key_H)
    assert win.shuffle_btn.isChecked()
    press(k.Key_A)
    assert win.aspect_index == 1
    press(k.Key_V)  # no subtitle tracks in a WAV: must not raise
    press(k.Key_I)
    press(k.Key_O, ctrl)
    press(k.Key_A, ctrl)
    press(k.Key_S, ctrl)
    assert calls == ["info", "open", "audio", "snap"]
    win.player.play()
    assert wait_until(lambda: win.player.duration() > 19_000)
    press(k.Key_5)
    assert wait_until(lambda: abs(win.player.position() - 10_000) < 1500)
    press(k.Key_End)
    assert wait_until(lambda: win.player.position() >= 18_000)
    press(k.Key_Home)
    assert wait_until(lambda: win.player.position() < 1500)
    win.player.pause()
    win.player.setPosition(5000)
    press(k.Key_Period)
    assert wait_until(lambda: win.player.position() > 5000)
    press(k.Key_Comma)
    assert wait_until(lambda: win.player.position() <= 5000)
    assert win.player.playbackState() == win.player.PlaybackState.PausedState
    win.resize(500, 300)
    QTest.qWait(30)
    assert (win.width(), win.height()) == (500, 300)
    press(k.Key_Escape)  # standalone: Escape closes
    assert wait_until(lambda: not win.isVisible())
    QCoreApplication.processEvents()


def test_plays_wav_and_steps_playlist(app, tmp_path):
    first = write_wav(tmp_path / "01.wav")
    second = write_wav(tmp_path / "02.wav")
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(first)
    assert wait_until(lambda: win.player.duration() > 900), win.status.text()
    assert win.playlist == [first, second]
    win.play_next()
    assert win.current == second
    assert wait_until(lambda: win.player.duration() > 900)
    win.close()
    QCoreApplication.processEvents()


def test_local_m3u_playlist_and_filter(app, tmp_path, no_online_lyrics):
    from PyQt6.QtCore import Qt

    (tmp_path / "music").mkdir()
    first = write_wav(tmp_path / "music" / "01.wav")
    second = write_wav(tmp_path / "music" / "02.wav")
    hls = tmp_path / "live.m3u8"
    hls.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:6\nseg1.ts\n", encoding="utf-8")
    lst = tmp_path / "mix.m3u"
    lst.write_text(
        '#EXTM3U\n#EXTINF:-1,third radio\nhttp://127.0.0.1:9/radio\n'  # out of order: lists show sorted by name
        '#EXTINF:1 group-title="Albania",Second\nmusic/02.wav\n#EXTINF:1 group-title="Greece",First Song\nmusic/01.wav\n',
        encoding="utf-8",
    )
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.show()
    win.load_file(lst)
    assert win.playlist == [first, second, "http://127.0.0.1:9/radio"]
    assert win.current == first and win.title == "First Song"
    assert wait_until(lambda: win.player.duration() > 900), win.status.text()
    win.filter.setText("alb")  # matches the group (tooltip), not only the name
    assert [win.playlist_view.item(i).isHidden() for i in range(3)] == [True, False, True]
    win.filter.setFocus()
    QTest.keyClick(win.filter, Qt.Key.Key_N)  # typing in the filter must not skip to the next entry
    assert win.filter.text() == "albn" and win.current == first
    win.filter.clear()
    win.play_next()
    win.play_next()
    assert win.current == "http://127.0.0.1:9/radio" and win.local is None
    assert win.windowTitle().startswith("third radio") and not win.lyrics
    win.load_file(hls)  # HLS media playlist: one stream, not a list of segments
    assert win.playlist == [hls]
    assert all(isinstance(p, Path) and p.suffix == ".wav" for p in no_online_lyrics)  # never for a stream
    win.close()
    QCoreApplication.processEvents()


def test_remote_m3u_over_http(app, tmp_path):
    import functools
    import threading
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    write_wav(tmp_path / "a.wav")
    write_wav(tmp_path / "b.wav")
    (tmp_path / "list.m3u8").write_text("#EXTM3U\n#EXTINF:-1,Channel A\na.wav\nb.wav\n", encoding="utf-8")
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    handler.log_message = lambda *a: None
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/"
    win = PlayerWindow()
    win.audio.setMuted(True)
    try:
        win.load_file(base + "missing.m3u")
        assert wait_until(lambda: win.status.text().startswith("Cannot open")), win.status.text()
        win.load_file(base + "gone.mp4")  # a stream that fails: the message is on the media area, not only the status
        assert wait_until(lambda: "Cannot play" in win.art.text()), win.status.text()
        assert win.art_page.isVisibleTo(win) and not win.video.isVisibleTo(win)
        win.load_file(base + "list.m3u8")
        assert wait_until(lambda: len(win.playlist) == 2), win.status.text()
        assert win.playlist == [base + "a.wav", base + "b.wav"] and win.title == "Channel A"
        assert wait_until(lambda: win.player.duration() > 900), win.status.text()  # played over HTTP
    finally:
        win.close()
        server.shutdown()
    QCoreApplication.processEvents()


def test_epg_parse_pick_and_grid(app, tmp_path):
    import gzip
    from datetime import datetime, timedelta

    now = datetime.now().astimezone().replace(second=0, microsecond=0)
    fmt = lambda t: t.strftime("%Y%m%d%H%M%S %z")  # noqa: E731
    xml = (
        '<tv><programme channel="ert1.gr" start="{a}" stop="{b}"><title>News</title></programme>'
        '<programme channel="ert1.gr" start="{b}" stop="{c}"><title>Film</title></programme>'
        '<programme channel="other" start="{a}" stop="{b}"><title>X</title></programme>'
        '<programme channel="ert1.gr" start="{old}" stop="{a}"><title>Old</title></programme></tv>'
    ).format(a=fmt(now), b=fmt(now + timedelta(hours=1)), c=fmt(now + timedelta(hours=3)), old=fmt(now - timedelta(days=1)))
    guide = parse_xmltv(gzip.compress(xml.encode()), {"ert1.gr"}, now, now + timedelta(hours=6))
    assert [title for _, _, title in guide["ert1.gr"]] == ["News", "Film"] and "other" not in guide
    assert parse_xmltv(b"<broken", {"x"}, now, now) == {}
    urls = [f"https://e.example/epg_ripper_{c}1.xml.gz" for c in ("AL", "GR", "GRX", "US")]
    assert pick_epg_urls(urls, {"GR"}) == [urls[1]]
    assert pick_epg_urls(urls[:2], set()) == urls[:2]  # few files: take them all

    lst = tmp_path / "tv.m3u"
    lst.write_text(
        '#EXTM3U x-tvg-url="https://e.example/a.xml"\n'
        '#EXTINF:-1 tvg-id="ert1.gr" tvg-country="GR",ERT 1\nhttp://127.0.0.1:9/ert1\n'
        '#EXTINF:-1,No guide\nhttp://127.0.0.1:9/x\n',
        encoding="utf-8",
    )
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(lst)
    assert win.epg_urls == ["https://e.example/a.xml"]
    win.load_file(lst, "https://mine.example/guide.xml.gz")  # a Live TV source's own guide wins
    assert win.epg_urls == ["https://mine.example/guide.xml.gz"]
    win.load_file(lst)
    win.net.get = lambda request: type("R", (), {"finished": type("S", (), {"connect": lambda *a: None})()})()
    win.show_guide()
    grid = win.guide
    assert grid.rows == [0]  # only channels with a tvg-id
    grid.programmes = guide
    grid.render()
    cells = [grid.table.item(0, c).text() for c in range(grid.table.columnCount()) if grid.table.item(0, c)]
    assert cells == ["News", "Film"]
    win._play(win.playlist[1])
    grid.table.cellDoubleClicked.emit(0, 0)
    assert win.current == "http://127.0.0.1:9/ert1"
    assert grid.table.verticalHeaderItem(0).text() == "ERT 1" and grid.table.horizontalHeaderItem(0).text()
    grid.filter.setText("ért")  # channel name filter, any case or accents
    assert not grid.table.isRowHidden(0)
    grid.filter.setText("skai")
    assert grid.table.isRowHidden(0)
    grid.render()  # new programmes arriving keep the filter
    assert grid.table.isRowHidden(0)
    grid.close()
    win.close()
    QCoreApplication.processEvents()


def test_parse_lyrics():
    assert parse_lyrics("[ar:Someone]\n[00:01.50]One\n[00:00.20][01:00]Two\n") == [(200, "Two"), (1500, "One"), (60_000, "Two")]
    assert parse_lyrics("[ti:X]\nHello\n\nWorld") == [(-1, "Hello"), (-1, ""), (-1, "World")]


def test_pick_lyrics_prefers_close_duration_and_synced():
    hits = [
        {"duration": 300, "syncedLyrics": "[00:01]far"},
        {"duration": 181, "syncedLyrics": None, "plainLyrics": "near plain"},
        {"duration": 179, "syncedLyrics": "[00:01]near"},
        "junk",
    ]
    assert pick_lyrics(hits, 180) == "[00:01]near"
    assert pick_lyrics([{"duration": "x", "plainLyrics": "p"}], 10) == "p"
    assert pick_lyrics({"error": 1}, 10) == ""


def test_audio_lyrics_and_fullscreen(app, tmp_path, no_online_lyrics):
    from PyQt6.QtCore import Qt

    song = write_wav(tmp_path / "Artist - Song.wav", seconds=10)
    (tmp_path / "Artist - Song.lrc").write_text("[00:00.00]first line\n[00:05.00]second line\n", encoding="utf-8")
    bare = write_wav(tmp_path / "Other.wav", seconds=10)
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.show()
    win.load_file(song)
    assert wait_until(lambda: win.player.duration() > 9000)
    assert win.art_page.isVisible() and not win.video.isVisible() and win.lyrics_view.isVisible()
    win._on_position(6000)
    assert win._lyric_index == 1 and "second line" in win.lyrics_view.toPlainText()
    win._on_position(1000)
    assert win._lyric_index == 0
    assert no_online_lyrics == []  # a local .lrc wins over the online search
    QTest.keyClick(win, Qt.Key.Key_F)
    assert wait_until(win.art_page.isFullScreen)
    win.resize(win.width() + 10, win.height())  # relayout must not drop fullscreen
    QTest.qWait(100)
    assert win.art_page.isFullScreen()
    QTest.keyClick(win, Qt.Key.Key_Escape)
    assert wait_until(lambda: not win.art_page.isFullScreen()) and win.isVisible() and not win.art_page.isWindow()
    win.load_file(bare)
    assert wait_until(lambda: no_online_lyrics == [bare])
    assert not win.lyrics_view.isVisible()
    win.close()


def test_show_info_lists_metadata(app, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: shown.append(a[2]))
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(write_wav(tmp_path / "a.wav", seconds=2))
    assert wait_until(lambda: win.player.duration() > 1500)
    win.show_info()  # used to crash the process (PyQt6 QMediaMetaData.keys())
    assert "FileFormat" in shown[0]
    win.close()

def test_decode_text_codepages():
    from tc_media_player.player_window import decode_text

    for text, enc in (
        ("\u039a\u03b1\u03bb\u03b7\u03bc\u03ad\u03c1\u03b1, \u03c4\u03b9 \u03ba\u03ac\u03bd\u03b5\u03b9\u03c2;", "cp1253"),
        ("\u0386\u03bb\u03bb\u03bf \u03ad\u03bd\u03b1 \u03c0\u03c1\u03c9\u03af \u03c3\u03c4\u03b7\u03bd \u0391\u03b8\u03ae\u03bd\u03b1.", "iso-8859-7"),
        ("\u041f\u0440\u0438\u0432\u0435\u0442, \u043a\u0430\u043a \u0434\u0435\u043b\u0430? \u0425\u043e\u0440\u043e\u0448\u043e.", "cp1251"),
        ("Caf\u00e9, tr\u00e8s bien. O\u00f9 est la gare? \u00c7a va.", "cp1252"),  # short Latin: no wild guess
        ("\u00bfQu\u00e9 tal, se\u00f1or? Ma\u00f1ana.", "cp1252"),
        ("Gr\u00fc\u00dfe \u2013 \u201equoted\u201c\u2026", "utf-8-sig"),
    ):
        srt = f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n"
        assert decode_text(srt.encode(enc)) == srt, enc


def test_parse_subtitles_srt_and_ass():
    srt = "1\r\n00:00:01,500 --> 00:00:03,000\r\n<i>Hello</i>\r\nthere\r\n\r\n2\r\n00:01:00,000 --> 00:01:02,250\r\nBye\r\n"
    assert parse_subtitles(srt) == [(1500, 3000, "Hello\nthere"), (60_000, 62_250, "Bye")]
    ass = "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n" \
          "Dialogue: 0,0:00:02.50,0:00:04.00,Default,,0,0,0,,{\\i1}One, two\\Nthree\n"
    assert parse_subtitles(ass) == [(2500, 4000, "One, two\nthree")]


def test_external_subtitles_and_lyrics_search(app, tmp_path, monkeypatch, no_online_lyrics):
    from PyQt6.QtWidgets import QInputDialog

    clip = write_wav(tmp_path / "Clip.wav", seconds=5)
    (tmp_path / "Clip.en.srt").write_bytes("1\n00:00:01,000 --> 00:00:02,000\nCaf\u00e9\n".encode("cp1252"))
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(clip)
    assert wait_until(lambda: win.player.duration() > 4000)
    win._on_position(1500)
    assert win.video.videoSink().subtitleText() == "Caf\u00e9"  # cp1252 fallback decoding
    win.cycle_subtitles()
    assert win.video.videoSink().subtitleText() == ""
    win.cycle_subtitles()
    win._on_position(2500)
    assert win.video.videoSink().subtitleText() == ""
    # A second file appears (e.g. a download): every file is in the menu and V reaches it.
    greek = "\u039a\u03b1\u03bb\u03b7\u03bc\u03ad\u03c1\u03b1, \u03c4\u03b9 \u03ba\u03ac\u03bd\u03b5\u03b9\u03c2;"
    el = tmp_path / "Clip.el.srt"
    el.write_bytes(f"1\n00:00:01,000 --> 00:00:02,000\n{greek}\n".encode("cp1253"))
    win._on_extra_saved((clip, el))
    labels = [a.text() for a in win.sub_btn.menu().actions()]
    assert labels == ["Off", "Clip.el.srt (file)", "Clip.en.srt (file)"] and win.sub_btn.isEnabled()
    assert [a.text() for a in win.sub_btn.menu().actions() if a.isChecked()] == ["Clip.el.srt (file)"]
    win._on_position(1500)
    assert win.video.videoSink().subtitleText() == greek  # cp1253 detected
    win.cycle_subtitles()
    assert win.sub_file == tmp_path / "Clip.en.srt"
    win.cycle_subtitles()
    assert win.sub_file is None and win.video.videoSink().subtitleText() == ""
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("Queen - Bohemian Rhapsody", True))
    win.search_lyrics()
    assert no_online_lyrics[-1] == "Queen - Bohemian Rhapsody"
    win.close()


def test_lyrics_from_tags(app, tmp_path, no_online_lyrics):
    from mutagen.id3 import SYLT, USLT
    from mutagen.wave import WAVE

    plain = write_wav(tmp_path / "plain.wav", seconds=3)
    tagged = WAVE(plain)
    tagged.add_tags()
    tagged.tags.add(USLT(encoding=3, lang="eng", desc="", text="Line one\nLine two"))
    tagged.save()
    synced = write_wav(tmp_path / "synced.wav", seconds=3)
    tagged = WAVE(synced)
    tagged.add_tags()
    tagged.tags.add(SYLT(encoding=3, lang="eng", format=2, type=1, text=[("Hi", 500), ("Bye", 61_250)]))
    tagged.save()
    assert tag_lyrics(plain) == "Line one\nLine two"
    assert parse_lyrics(tag_lyrics(synced)) == [(500, "Hi"), (61_250, "Bye")]
    assert tag_lyrics(tmp_path / "missing.wav") == ""
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(synced)
    assert wait_until(lambda: win.player.duration() > 2000)
    assert win.lyrics == [(500, "Hi"), (61_250, "Bye")] and no_online_lyrics == []
    win.close()


def test_save_tag_lyrics(tmp_path):
    from mutagen.wave import WAVE

    song = write_wav(tmp_path / "s.wav", seconds=1)
    assert save_tag_lyrics(song, "[00:01.00]Hello")
    assert tag_lyrics(song) == "[00:01.00]Hello"
    assert WAVE(song).tags.version[:2] == (2, 3)  # new tags as v2.3 for Windows Explorer
    assert not save_tag_lyrics(song, "other")  # never overwrites existing lyrics
    assert tag_lyrics(song) == "[00:01.00]Hello"
    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"not audio")
    with pytest.raises(Exception):
        save_tag_lyrics(junk, "x")
    assert junk.read_bytes() == b"not audio"


GREEK_PLAIN = "Αν μ΄ αγαπάς\n\nθα 'ρθω κοντά σου\nξανά"
GREEK_TIMED = "[00:01.00]ΑΝ Μ' ΑΓΑΠΑΣ\n[00:02.00]θα 'ρθω κοντά σου\n[00:03.00]ξανά"


def test_pick_timed_lyrics_never_takes_another_song():
    hit = {"duration": 100, "syncedLyrics": GREEK_TIMED}
    assert pick_timed_lyrics([None, {"duration": 100}, hit], 101.5, GREEK_PLAIN) == GREEK_TIMED
    assert pick_timed_lyrics([hit], 110, GREEK_PLAIN) == ""  # another recording
    assert pick_timed_lyrics([hit], 100, "εντελώς άλλο τραγούδι") == ""
    assert pick_timed_lyrics([{"duration": 100, "syncedLyrics": "no times"}], 100, "no times") == ""
    assert pick_timed_lyrics({"error": 1}, 100, "x") == ""


def test_timed_lookup_replaces_plain_lyrics(app, tmp_path, no_online_lyrics):
    import json
    from types import SimpleNamespace

    from PyQt6.QtNetwork import QNetworkReply

    song, lrc = write_wav(tmp_path / "a.wav", seconds=10), tmp_path / "a.lrc"
    save_tag_lyrics(song, GREEK_PLAIN)
    lrc.write_text(GREEK_PLAIN, encoding="utf-8")
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(song)
    assert wait_until(lambda: no_online_lyrics == [song])  # plain lyrics: look for timed ones

    def reply(text):
        data = json.dumps([{"duration": 10, "syncedLyrics": text}]).encode()
        win._on_lyrics_reply(SimpleNamespace(readAll=lambda: data, error=lambda: QNetworkReply.NetworkError.NoError), song)

    reply("[00:01.00]another song")
    assert win.lyrics[0][0] == -1 and lrc.read_text(encoding="utf-8") == GREEK_PLAIN
    reply(GREEK_TIMED)
    assert win.lyrics[0] == (1000, "ΑΝ Μ' ΑΓΑΠΑΣ")
    assert lrc.read_text(encoding="utf-8") == tag_lyrics(song) == GREEK_TIMED
    assert (tmp_path / "a.lrc.bak").read_text(encoding="utf-8") == GREEK_PLAIN
    win._use_lyrics(song, "[00:09.00]other")  # timed ones are never replaced
    assert lrc.read_text(encoding="utf-8") == tag_lyrics(song) == GREEK_TIMED
    win.close()


def test_manual_search_asks_before_overwriting_lyrics(app, tmp_path, monkeypatch, no_online_lyrics):
    import json
    from types import SimpleNamespace

    from mutagen.id3 import SYLT
    from mutagen.wave import WAVE
    from PyQt6.QtNetwork import QNetworkReply
    from PyQt6.QtWidgets import QMessageBox

    song, lrc = write_wav(tmp_path / "a.wav", seconds=3), tmp_path / "a.lrc"
    tagged = WAVE(song)
    tagged.add_tags()
    tagged.tags.add(SYLT(encoding=3, lang="eng", format=2, type=1, text=[("wrong", 500)]))
    tagged.save()
    lrc.write_text(GREEK_TIMED, encoding="utf-8")
    old_tag = tag_lyrics(song)
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(song)
    assert wait_until(lambda: win.player.duration() > 2000)
    asked = []

    def search(answer, text):
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or answer)
        data = json.dumps([{"duration": 3, "plainLyrics": text}]).encode()
        reply = SimpleNamespace(readAll=lambda: data, error=lambda: QNetworkReply.NetworkError.NoError)
        win._on_lyrics_reply(reply, song, "some words")

    search(QMessageBox.StandardButton.No, "right")
    assert win.lyrics == [(-1, "right")] and len(asked) == 1
    assert lrc.read_text(encoding="utf-8") == GREEK_TIMED and tag_lyrics(song) == old_tag
    search(QMessageBox.StandardButton.Yes, "right")
    assert lrc.read_text(encoding="utf-8") == tag_lyrics(song) == "right"
    assert (tmp_path / "a.lrc.bak").read_text(encoding="utf-8") == GREEK_TIMED
    win.close()


def test_tap_to_sync(app, tmp_path):
    from PyQt6.QtCore import Qt

    song = write_wav(tmp_path / "a.wav", seconds=3)
    write_wav(tmp_path / "b.wav", seconds=3)
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.show()
    win.load_file(song)
    assert wait_until(lambda: win.player.duration() > 2000)
    tap = lambda: QTest.keyClick(win, Qt.Key.Key_T)  # noqa: E731
    tap()
    assert win._taps is None  # nothing to sync
    win._show_lyrics(parse_lyrics(GREEK_PLAIN))
    tap()
    assert win._taps == [] and len(win.lyrics) == 3  # blank lines need no tap
    QTest.keyClick(win, Qt.Key.Key_Escape)
    assert win._taps is None and win.isVisible() and win.lyrics[0][0] == -1
    tap()
    for count, pos in ((1, 500), (2, 1200)):
        assert wait_until(lambda: win.player.position() >= pos)
        tap()
        assert len(win._taps) == count
    assert wait_until(lambda: "lines left" in win.status.text())  # the end keeps the taps and this song
    assert win.current == song and len(win._taps) == 2
    win.player.setPosition(800)  # redo from the second line
    assert wait_until(lambda: len(win._taps) == 1)
    win.player.play()
    for pos in (1000, 1500):
        assert wait_until(lambda: win.player.position() >= pos)
        tap()
    assert win._taps is None and win.status.text() == "Lyrics synced and saved"
    saved = parse_lyrics((tmp_path / "a.lrc").read_text(encoding="utf-8"))
    assert [text for _, text in saved] == ["Αν μ΄ αγαπάς", "θα 'ρθω κοντά σου", "ξανά"]
    assert all(want <= ms < want + 300 for (ms, _), want in zip(saved, (500, 1000, 1500)))
    assert win.lyrics == saved == parse_lyrics(tag_lyrics(song))
    win.close()


def test_every_button_has_icon_label_and_description(app):
    from PyQt6.QtWidgets import QToolButton

    from tc_media_player.icons import ICONS, icon

    assert all(not icon(name, "#fff").isNull() for name in ICONS)
    win = PlayerWindow()
    buttons = [b for b in win.findChildren(QToolButton) if not b.objectName().startswith("qt_") and b.toolTip()]
    assert len(buttons) >= 19
    assert [b.toolTip() for b in buttons if b.icon().isNull() or not b.text()] == []
    win.toggle_mute()
    assert win.mute_btn.text() == "Unmute"
    win.close()


def test_quits_when_tc_host_window_is_gone(app, monkeypatch):
    import ctypes

    quits = []
    monkeypatch.setattr(QApplication, "quit", lambda: quits.append(1))
    user32 = ctypes.windll.user32
    user32.CreateWindowExW.restype = ctypes.c_void_p
    host = user32.CreateWindowExW(0, "STATIC", "host", 0, 0, 0, 50, 50, None, None, None, None)
    win = PlayerWindow()
    win.parent_hwnd = host
    win._check_host()
    assert quits == []
    user32.DestroyWindow(ctypes.c_void_p(host))
    win._check_host()
    assert quits == [1]
    win.parent_hwnd = 0
    win.close()


def test_window_opens_wide_enough_for_the_button_row(app):
    from PyQt6.QtWidgets import QToolBar

    window = PlayerWindow()
    needed = window.findChild(QToolBar).sizeHint().width() + 8
    assert window.width() >= min(needed, window.screen().availableGeometry().width())
    window.resize(needed, 600)
    window.show()
    assert wait_until(lambda: window.status.isVisible() and window.status.width() > 200)


def test_delete_removes_file_sidecars_and_plays_next(app, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    first = write_wav(tmp_path / "01.wav")
    second = write_wav(tmp_path / "02.wav")
    for name in ("01.en.srt", "01.lrc", "01 notes.txt", "01.mkv"):  # last two are not sidecars of 01.wav
        (tmp_path / name).write_text("x")
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(first)
    assert wait_until(lambda: win.player.duration() > 900), win.status.text()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    win.delete_current()
    assert first.exists()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    win.delete_current()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["01 notes.txt", "01.mkv", "02.wav"]
    assert win.playlist == [tmp_path / "01.mkv", second]
    assert win.current in win.playlist  # moved on (the fake 01.mkv is unplayable, so it may skip to 02)
    win.close()
    QCoreApplication.processEvents()


def test_open_dialog_starts_in_last_played_dir(app, tmp_path, monkeypatch):
    from tc_media_player import player_window

    starts = []
    monkeypatch.setattr(player_window.QFileDialog, "getOpenFileName", lambda parent, title, start, types: (starts.append(start), ("", ""))[1])
    folder = tmp_path / "Μουσική, 1"
    folder.mkdir()
    song = write_wav(folder / "a.wav")
    win = PlayerWindow()
    win.load_file(song)
    win.close()
    win = PlayerWindow()  # a new session
    win.open_dialog()
    win.settings.setValue("last_dir", str(tmp_path / "deleted"))
    win.open_dialog()
    win.close()
    assert starts == [str(folder), "C:\\"]


def test_clear_playlist(app, tmp_path):
    song = write_wav(tmp_path / "a.wav", seconds=5)
    win = PlayerWindow()
    win.load_file(song)
    assert wait_until(lambda: win.player.position() > 0)
    win.playlist_panel.layout().itemAt(2).layout().itemAt(0).widget().click()  # Clear, beside the fetch box
    QTest.qWait(100)
    assert win.playlist == [] and win.playlist_view.count() == 0 and win.current is None
    assert win.player.source().isEmpty() and win.time_label.text() == "0:00 / 0:00"
    win.play_next()
    win.play_previous()
    assert song.is_file()
    win.load_file(song)  # usable again
    assert win.playlist == [song]
    win.close()


def test_subtitle_delay_and_wheel_volume(app, tmp_path):
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtGui import QKeyEvent, QWheelEvent

    def press(key):
        win.handle_key(QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))

    def wheel(widget, delta):
        QApplication.sendEvent(widget, QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        ))

    win = PlayerWindow()
    press(Qt.Key.Key_X)
    assert win.sub_delay == 0  # no external subtitles
    win.subs = [(1000, 2000, "hi")]
    press(Qt.Key.Key_X)
    win._render_subs(1100)
    assert win._sub_text == ""
    win._render_subs(1250)
    assert win._sub_text == "hi"
    press(Qt.Key.Key_Z)
    press(Qt.Key.Key_Z)
    win._render_subs(750)
    assert win.sub_delay == -250 and win._sub_text == "hi"
    win.load_file(write_wav(tmp_path / "a.wav"))
    assert win.sub_delay == 0

    win.volume.setValue(50)
    wheel(win.video, 120)
    wheel(win.art, 120)
    assert win.volume.value() == 60
    wheel(win.art, -240)
    wheel(win.lyrics_view, 120)
    assert win.volume.value() == 50
    win.close()


def test_keys_ignored_while_hidden_or_typing(app, tmp_path):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtWidgets import QTextEdit

    win = PlayerWindow()
    hits = []
    win.handle_key = lambda event: hits.append(event.key()) or True
    space = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    assert win.eventFilter(win, space) is False and not hits  # never shown
    win.show()
    editor = QTextEdit()
    editor.show()
    editor.setFocus()
    QCoreApplication.processEvents()
    if QApplication.focusWidget() is editor:  # offscreen focus is best effort
        assert win.eventFilter(editor, space) is False and not hits
    editor.clearFocus()
    editor.close()
    QCoreApplication.processEvents()
    assert win.eventFilter(win, space) is True and hits == [Qt.Key.Key_Space]
    win.close()


def test_missing_extras_and_folder_open(tmp_path):
    from tc_media_player.player_window import folder_playlist, missing_extras

    for name in ("a.mp4", "a.en.srt", "b.mkv", "s1.mp3", "s1.lrc", "s2.flac", "notes.txt"):
        (tmp_path / name).write_bytes(b"")
    files = folder_playlist(tmp_path)
    assert [p.name for p in files] == ["a.mp4", "b.mkv", "s1.mp3", "s2.flac"]
    videos, songs = missing_extras(files)
    assert [p.name for p in videos] == ["b.mkv"] and [p.name for p in songs] == ["s2.flac"]


def test_zoom_keeps_picture_bottom_and_live_tv(app, monkeypatch):
    from tc_media_player.player_window import FREE_TV

    win = PlayerWindow()
    win.video_box.show()
    win.video_box.resize(400, 300)
    win._place_video()
    assert win.video.geometry().getRect() == (0, 0, 400, 300)
    win.change_zoom(4)  # 200%: full-height picture (no video yet), so its bottom edge stays at the box bottom
    assert win.zoom == 2.0 and win.video.geometry().getRect() == (-200, -300, 800, 600)
    win.change_zoom(100)
    assert win.zoom == 4.0
    win.change_zoom(-100)
    assert win.zoom == 1.0 and win.video.geometry().getRect() == (0, 0, 400, 300)
    opened = []
    monkeypatch.setattr(win, "load_file", lambda url, epg="": opened.append((url, epg) if epg else url))
    monkeypatch.setattr("tc_media_player.player_window.QDesktopServices.openUrl", lambda url: opened.append(url))
    sources = win.tv_sources_path
    sources.unlink(missing_ok=True)

    def menu_texts():
        win._fill_tv_menu()
        return [a.text() for a in win.tv_btn.menu().actions() if not a.isSeparator()]

    from tc_media_player.player_window import LIVE_TV_DEFAULTS

    assert len(menu_texts()) == len(LIVE_TV_DEFAULTS) + 1 and sources.is_file()  # defaults written on first use + "Edit sources…"
    win.tv_btn.menu().actions()[0].trigger()
    assert opened == [FREE_TV] and not win.playlist_panel.isHidden()
    i = max(i for i, s in enumerate(LIVE_TV_DEFAULTS) if "epg" in s)  # a source naming its own TV guide
    win.tv_btn.menu().actions()[i].trigger()
    assert opened[-1] == (LIVE_TV_DEFAULTS[i]["url"], LIVE_TV_DEFAULTS[i]["epg"])
    win.tv_btn.menu().actions()[-1].trigger()  # Edit sources…
    assert opened[-1].toLocalFile() == str(sources).replace("\\", "/")
    # The user's own list: Notepad's BOM, an entry without a url and a non-dict are skipped.
    sources.write_text('[{"name": "Mine", "url": "C:/tv/my.m3u"}, {"name": "no url"}, 3]', encoding="utf-8-sig")
    assert menu_texts() == ["Mine", "Edit sources…"]
    sources.write_text("[{oops", encoding="utf-8")
    assert menu_texts() == ["Edit sources…"] and "live_tv.json" in win.status.text()
    sources.unlink()
    win.close()


def test_new_playlist_starts_with_first_filtered_entry(app, monkeypatch):
    win = PlayerWindow()
    played = []
    monkeypatch.setattr(win, "_play", played.append)
    win.filter.setText("greece")
    win._set_playlist([("http://a/1", "Top Channel", {"group-title": "Albania"}), ("http://g/1", "ERT1", {"group-title": "Greece"})])
    assert played == ["http://g/1"]
    win.close()


def test_stream_shows_loading_until_connected_also_on_channel_change(app):
    from PyQt6.QtMultimedia import QMediaPlayer

    window = PlayerWindow()
    a, b = "http://127.0.0.1:9/a.m3u8", "http://127.0.0.1:9/b.m3u8"
    window._set_playlist([(a, "Channel A", {}), (b, "Channel B", {})], start=a)
    assert window.status.text() == f"Loading Channel A: {a}"
    window._on_media_status(QMediaPlayer.MediaStatus.LoadedMedia)
    assert window.status.text() == "Channel A"
    assert "Channel A</span>" in window.file_label.text() and window.file_label.text().endswith(a)  # name before address
    window.play_next()
    window._update_view()  # what hasVideoChanged/metaDataChanged trigger on the switch
    assert "Loading Channel B" in window.art.text() and b in window.art.text()
    window._on_media_status(QMediaPlayer.MediaStatus.BufferedMedia)
    assert window.status.text() == "Channel B"
