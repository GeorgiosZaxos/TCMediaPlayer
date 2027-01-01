"""Finding a song from its words, and renaming its file. LRCLIB and Whisper are replaced; nothing goes online."""

import json
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QInputDialog
from mutagen.id3 import ID3, TIT2
from test_player import app, destroy_windows, no_online_lyrics, wait_until, write_wav  # noqa: F401
from tc_media_player import identify
from tc_media_player.player_window import PlayerWindow

LYRICS = "Θα 'ναι στις νύχτες της σιωπής\nΘα 'ναι στα φύλλα της χαράς\nΠούλα με λοιπόν στο ξαναλέω\nΦίλα με δεν ξέρω ίσως αργά"
HEARD = ["Θα 'ναι στις νυχτες της σιωπης", "Θα 'ναι στα φύλλη της χαράς", "Πούλα με λοιπόν, στο ξαναλέω", "Φίλα δεν ξέρω ίσως αργά"]


def names(*args):
    return [m[1:] for m in identify.matches(*args)]


def song(n, artist, title, lyrics=LYRICS):
    return {"id": n, "artistName": artist, "trackName": title, "plainLyrics": lyrics}


def test_greek_songs_come_from_stixoi(monkeypatch):
    asked = []

    def fetch(url):
        asked.append(url)
        if "/search?" in url:
            return "".join(f'<a class="x" href="/songs/{n}"><span class="font-medium">{t}</span> · Κάποιος Συνθέτης1998</a>'
                           for n, t in ((1, "Άλλο"), (2, "Πούλα με")))
        text = LYRICS if url.endswith("/2") else "κάτι τελείως διαφορετικό που δεν ταιριάζει πουθενά"
        lines = "".join(f'<span class="whitespace-pre-wrap ">{line}</span>' for line in text.splitlines())
        singers = "".join(f'<span aria-hidden="true">🎤</span><span><a class="y" href="/artists/{i}">{name}</a></span>'
                          for i, name in enumerate(("Πυξ Λαξ", "Πλιάτσικας Φίλιππος")))
        return (f'<div id="lyrics">{lines}</article><section id="performances"><template id="P:d"></template></section>'
                f'<div hidden id="S:d">{singers}</div><script></script>')
    monkeypatch.setattr(identify, "fetch", fetch)
    # the first recording first
    assert names("01 - Συναυλία", HEARD) == [("Πυξ Λαξ", "Πούλα με"), ("Πλιάτσικας Φίλιππος", "Πούλα με")]
    assert len(asked) == 3
    inline = '<section id="performances">🎤</span><span><a href="/artists/1">Α &amp; Β</a></section>🎤</span><span><a href="/artists/2">Γ</a>'
    assert identify.greek_singers(inline) == ["Α & Β"] and identify.greek_singers("") == []
    assert names("01 - Φίλιππος Πλιάτσικας live", HEARD)[0] == ("Φίλιππος Πλιάτσικας", "Πούλα με")


def test_genius_finds_the_song_and_lrclib_confirms_it(monkeypatch):
    sung = ["You don't have to be rich", "To be my girl today", "I just want your extra time", "And your sweet little kiss"]

    def fetch(url, token=""):
        assert token == "secret"
        title = ["Cover", "Prince"] if url.endswith("q=kiss") else ["Cover"]
        hits = [("Cover", "Other")] * ("extra" in url) + [(a, "Kiss (Live)") for a in reversed(title)]
        return json.dumps({"response": {"hits": [
            {"type": "song", "result": {"primary_artist": {"name": a}, "title": t}} for a, t in hits]}})
    monkeypatch.setattr(identify, "fetch", fetch)
    monkeypatch.setattr(identify, "search", lambda q: [song(1, "x", "Kiss", "\n".join(sung))] if "kiss" in q else [])
    assert names("05 - concert", sung, "secret") == [("Prince", "Kiss"), ("Cover", "Kiss")]
    assert names("05 - cover", sung, "secret")[0] == ("Cover", "Kiss")
    monkeypatch.setattr(identify, "search", lambda q: [song(1, "x", "Kiss", "quite other words that never fit at all")])
    assert names("05 - concert", sung, "secret") == []


def test_ranking_keeps_the_first_place_of_a_repeated_artist():
    found = [(0.95, "Bowie", "Heroes"), (0.95, "Cover", "Heroes"), (0.95, "BOWIE", "Heroes (Live)"), (0.9, "In File", "Heroes")]
    assert [m[1] for m in identify.ranked("05 - in file", found)] == ["In File", "Bowie", "Cover"]


def test_match_needs_four_fitting_lines(monkeypatch):
    monkeypatch.setattr(identify, "match_greek", lambda *a: [])
    songs = [song(1, "Διασκευή", "Πούλα με"), song(2, "Πυξ Λαξ", "Πούλα με"), song(3, "Πυξ Λαξ", "Πούλα με"),
             song(4, "Άλλος", "Άλλο", "κάτι τελείως διαφορετικό που δεν ταιριάζει πουθενά")]
    monkeypatch.setattr(identify, "search", lambda q: songs if "πούλα με" in q.lower() else songs[3:])
    assert names("01 - Συναυλία", HEARD) == [("Πυξ Λαξ", "Πούλα με"), ("Διασκευή", "Πούλα με")]  # listed most often
    assert names("01 - Διασκευή", HEARD)[0] == ("Διασκευή", "Πούλα με")  # named in the file name
    assert names("01 - Συναυλία", HEARD[:3]) == []
    songs[:3] = []
    assert names("01 - Συναυλία", HEARD) == []


def test_names_and_whisper_output(tmp_path):
    assert identify.queries("02 - Φίλιππος Πλιάτσικας & Μπάμπης Στόκας στο Μουσικό Κουτί ｜ 2020", [])[1:] == \
        ["Φίλιππος Πλιάτσικας", "Μπάμπης Στόκας", "Μουσικό Κουτί"]
    assert identify.split_track("99 Luftballons") == ("", "99 Luftballons")
    assert identify.song_path(tmp_path / "07 - x.mp3", "AC/DC", "Who?").name == "07 - AC_DC - Who_.mp3"
    assert identify.song_path(tmp_path / "x.y.flac", "Α", "Β").name == "Α - Β.flac"
    assert identify.heard(json.dumps({"text": " ♪ Ψέματα ♪"})) == "Ψέματα"
    assert identify.heard('{"text":"Υπότιτλοι AUTHORWAVE"}') == identify.heard("Input #0, mp3") == ""


@pytest.mark.usefixtures("no_online_lyrics", "destroy_windows")
def test_identify_renames_with_lyrics_and_undo(app, tmp_path, monkeypatch):  # noqa: F811
    path = write_wav(tmp_path / "03 - concert.wav")
    (tmp_path / "03 - concert.lrc").write_text("x")
    other = write_wav(tmp_path / "04 - concert.wav")
    model = tmp_path / "m.bin"
    model.touch()
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.settings.setValue("whisper_model", str(model))
    written = []
    monkeypatch.setattr("tc_media_player.player_window.shutil.which", lambda _n: "ffmpeg")
    monkeypatch.setattr(identify, "listen", lambda *a: HEARD)
    monkeypatch.setattr(identify, "write_names", lambda p, n: written.append((p.name, n)) or {"artist": [], "title": ["old"]})
    win.load_file(path)
    win.player.pause()
    assert wait_until(lambda: win.player.duration() > 900), win.status.text()

    monkeypatch.setattr(identify, "matches", lambda *a: [])
    win.identify_song()
    assert wait_until(lambda: "Not identified" in win.status.text()) and path.exists()

    shown = []
    monkeypatch.setattr(identify, "matches", lambda *a: [(1.0, "Άλλος", "Πούλα με"), (0.9, "Πυξ Λαξ", "Πούλα με")])
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a: shown.append(a[3]) or ("", False))
    win.identify_song()
    assert wait_until(lambda: "Nothing was changed" in win.status.text()) and path.exists()
    assert shown == [["1. Άλλος - Πούλα με  (100%)", "2. Πυξ Λαξ - Πούλα με  (90%)"]]
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a: (a[3][1], True))
    win.identify_song()
    new = tmp_path / "03 - Πυξ Λαξ - Πούλα με.wav"
    assert wait_until(new.exists) and new.with_suffix(".lrc").exists() and not path.exists()
    assert win.current == new and win.playlist == [new, other] and win.playlist_view.item(0).text() == new.name
    assert written[0] == (new.name, {"artist": ["Πυξ Λαξ"], "title": ["Πούλα με"]})

    win.undo_identify()
    assert path.exists() and path.with_suffix(".lrc").exists() and not new.exists() and win.playlist == [path, other]
    assert written[1] == (path.name, {"artist": [], "title": ["old"]}) and win._identified is None

    new.write_text("someone else's")
    win._rename_song(path, new, {})
    assert "already exists" in win.status.text() and path.exists() and new.read_text() == "someone else's"
    win.close()


def test_write_names_returns_the_old_tags(tmp_path):
    path = tmp_path / "a.mp3"
    path.write_bytes((b"\xff\xfb\x90\x00" + bytes(413)) * 20)
    ID3().save(path)
    tags = ID3(path)
    tags.add(TIT2(encoding=3, text="old"))
    tags.save(path)
    old = identify.write_names(path, {"artist": ["Α"], "title": ["Β"]})
    assert old == {"artist": [], "title": ["old"]} and str(ID3(path)["TPE1"]) == "Α"
    identify.write_names(path, old)
    assert "TPE1" not in ID3(path) and str(ID3(path)["TIT2"]) == "old"


def test_transcribe_writes_down_what_is_heard(app, tmp_path, monkeypatch, no_online_lyrics):
    song = write_wav(tmp_path / "a.wav", seconds=10)
    monkeypatch.setattr(PlayerWindow, "_whisper", lambda self, action: ("ffmpeg", "model"))
    monkeypatch.setattr(identify, "transcribe_song", lambda *a: [(1500, 4000, "hello darkness my old friend"), (4000, 6000, "again")])
    win = PlayerWindow()
    win.audio.setMuted(True)
    win.load_file(song)
    assert wait_until(lambda: win.player.duration() > 0)
    win.transcribe_song()
    assert wait_until(lambda: win.lyrics == [(1500, "hello darkness my old friend"), (4000, "again")])
    assert (tmp_path / "a.lrc").read_text(encoding="utf-8") == "[00:01.500]hello darkness my old friend\n[00:04.000]again"
    win.close()


def test_guided_writes_heard_lines_as_lyrics_and_keeps_the_rest():
    lyrics = ["Hello darkness, my old friend", "", "I've come to talk with you again"]
    segments = [(1000, 5000, "hello darkness my old fiend i've come to talk with you again"),  # two lines in one
                (6000, 8000, "something not in the lyrics at all"), (9000, 11000, "Hello darkness my old friend")]  # a repeat
    assert identify.guided(segments, lyrics) == [
        (1000, "Hello darkness, my old friend"), (2538, "I've come to talk with you again"),
        (6000, "something not in the lyrics at all"), (9000, "Hello darkness, my old friend")]
    assert identify.guided(segments[1:2], []) == [(6000, "something not in the lyrics at all")]


def test_misheard_lines_are_written_from_the_order_of_the_lyrics(monkeypatch):
    lyrics = ["Μέσα στο τζάκετ μου σκυφτός", "γραμμή Βικτώρια Πειραιά", "καθώς στριγγλίζουν οι γραμμές",
              "Φριχτές οι φάτσες γύρω μου", "και με κοιτούν ειρωνικά", "μες στο δωμάτιο μοναχός", "κι ο Ντίλαν να μου τραγουδά"]
    segments = [(30000, 33000, "γραμμή Βικτώρια Πειραιά"), (34000, 37000, "καθώς τριγλίζουν οι γραμμές"),
                (38000, 39000, "να με αρχίσει. Έλα!"), (52000, 54000, "Έχεις εφάξες γύρω μου"),
                (56000, 58000, "και με κοιτούν ηρωνικά"), (60000, 61000, "Ευχαριστώ."), (64000, 66000, "κι ο Τίλαν να μου τραγουδά")]
    assert identify.guided(segments, lyrics) == list(zip((26000, 30000, 34000, 52000, 56000, 60000, 64000), lyrics))

    # three or more lines never heard are left out, and what was heard there stays
    other = ["Άλλη στροφή εντελώς", "δεν την είπε ποτέ", "ούτε κι αυτή εδώ"]
    assert [t for _, t in identify.guided(segments[:3] + segments[4:5], [*lyrics[1:3], *other, lyrics[4]])] == [
        *lyrics[1:3], "να με αρχίσει. Έλα!", lyrics[4]]

    runs = []
    monkeypatch.setattr(identify, "transcribe", lambda *a, **k: runs.append(a[3:4]) or [(*s, "el") for s in segments])
    identify.transcribe_song(Path("x.mp3"), "ffmpeg", "model", 70, "el", lyrics)
    assert runs == [()]  # not again in the solo: no line is missing there


def test_log_level_is_kept_and_hides_what_is_below_it(app, no_online_lyrics):
    win = PlayerWindow()
    levels = {a.text(): a for a in win.status.actions()}
    levels["Log: Errors only"].trigger()
    identify.log.info("hidden")
    levels["Log: Everything (debug)"].trigger()
    identify.log.debug("shown")
    text = win.log_path.read_text(encoding="utf-8")
    assert "shown" in text and "hidden" not in text and win.settings.value("log_level") == "DEBUG"
    levels["Log: Steps (normal)"].trigger()
    win.close()


def test_lyrics_language_skips_detection_for_greek_and_english():
    assert identify.lyrics_language(["Άπονη καρδιά", "Δεν καταλαβαίνεις"]) == "el"
    assert identify.lyrics_language(["Hello darkness, my old friend", "I've come to talk with you again"]) == "en"
    assert identify.lyrics_language(["Non, je ne regrette rien", "Ni le bien qu'on m'a fait"]) == "auto"
    assert identify.lyrics_language(["Nel blu dipinto di blu", "Felice di stare lassù"]) == "auto"
    assert identify.lyrics_language([]) == "auto"


def test_transcribe_song_drops_other_languages_and_listens_again_to_silent_stretches(monkeypatch):
    runs = []

    def fake(path, ffmpeg, model, start=0.0, length=identify.LONGEST, language="auto"):
        runs.append((start, language))
        if language == "auto":  # first pass: one line, then nothing for 40 s (the Russian line was filtered already)
            return [(30000, 34000, "Πες μου λοιπόν", "el")]
        return [(60000, 64000, "που σε ρωτάω", "el"), (20000, 21000, "before the gap", "el")]

    monkeypatch.setattr(identify, "transcribe", fake)
    assert identify.transcribe_song(Path("x.mp3"), "ffmpeg", "model", 80) == [
        (30000, 34000, "Πες μου λοιπόν"), (60000, 64000, "που σε ρωτάω")]
    assert runs == [(0.0, "auto"), (33.0, "el")]
    runs.clear()
    identify.transcribe_song(Path("x.mp3"), "ffmpeg", "model", 80, "el")  # Greek lyrics: no detection
    assert runs[0] == (0.0, "el")
