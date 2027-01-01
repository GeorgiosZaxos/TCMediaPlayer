"""Finds a song's artist and title: Whisper writes down some sung lines, which are matched with the
lyrics on stixoi.info for Greek songs, and on LRCLIB for the rest, which Genius finds by their lyrics."""

from __future__ import annotations

import html
import json
import logging
import re
import subprocess
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from statistics import median
from urllib.parse import unquote, urlencode

import mutagen

from tc_media_player import APP_NAME

log = logging.getLogger(__name__)
SEARCH = "https://lrclib.net/api/search"
GREEK = "https://stixoi.info"
GENIUS = "https://api.genius.com/search"
SAMPLE = 90.0  # seconds listened to, from the middle of the song
Match = tuple[float, str, str]  # score, artist (can be ''), title
LONGEST = 15 * 60.0  # a longer file is a concert, not a song
MATCH = 0.8  # right songs scored 0.95 or more, wrong ones up to 0.71


def _escape(value: str) -> str:
    """For an option inside an ffmpeg filter: once for the option, once for the filter list."""
    return re.sub(r"([\\'\[\],;])", r"\\\1", re.sub(r"([\\':])", r"\\\1", value))


def heard(line: str) -> str:
    """The words in one line of Whisper's output, or ''."""
    try:
        text = json.loads(line)["text"].strip(" ♪")
    except (ValueError, TypeError, KeyError):
        return ""  # ffmpeg's own messages share the stream
    # Whisper fills silence with subtitle credits it saw in training
    return "" if re.search(r"authorwave|^υπότιτλοι|^\W*μουσική\W*$", text, re.I) else text


def transcribe(path: Path, ffmpeg: str, model: str, start: float = 0.0, length: float = LONGEST,
               language: str = "auto") -> list[tuple[int, int, str, str]]:
    """What Whisper hears from `start` for `length` seconds: (start ms, end ms, words, language) in the file's time.

    With language "auto", only the lines in the language most heard: in music Whisper invents lines in others."""
    whisper = f"whisper=model={_escape(model.replace(chr(92), '/'))}:language={language}:queue=30:"
    began = time.monotonic()
    run = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-ss", f"{start:.3f}", "-t", f"{length}", "-i", str(path),
         "-map", "0:a:0", "-af", rf"aresample=16000,{whisper}destination=pipe\\:2:format=json", "-f", "null", "-"],
        stderr=subprocess.PIPE, timeout=1800, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    output = run.stderr.decode("utf-8", "replace")
    if run.returncode:
        raise RuntimeError("listening failed: " + (output.strip().splitlines() or ["no message"])[-1])
    offset = round(start * 1000)
    found = [(offset + seg["start"], offset + seg["end"], text, seg.get("language", "")) for line in output.splitlines()
             if (text := heard(line)) and (seg := json.loads(line))]
    main = Counter(lang for *_, lang in found).most_common(1)[0][0] if found else ""
    log.info("Listened to %s from %.1f s, language %s: %d segments in %.1f s",
             path.name, start, language, len(found), time.monotonic() - began)
    for begin, end, text, lang in found:
        log.debug("%s %6.1f-%6.1f [%s] %s", "heard" if lang == main else "dropped", begin / 1000, end / 1000, lang, text)
    return [seg for seg in found if seg[3] == main]


def transcribe_song(path: Path, ffmpeg: str, model: str, duration: float, language: str = "auto",
                    lyrics: list[str] = []) -> list[tuple[int, int, str]]:
    """The whole song. Whisper sometimes returns nothing for a stretch it did hear, so a silent stretch of more than
    10 s after the first line is listened to again on its own, unless no line of `lyrics` is missing there.
    A known `language` skips its detection."""
    segments = transcribe(path, ffmpeg, model, language=language)
    if not segments:
        return []
    language = segments[0][3]
    gaps = list(zip([end for _, end, *_ in segments], [begin for begin, *_ in segments[1:]] + [round(duration * 1000)]))
    placed = place([seg[:3] for seg in segments], lyrics)
    for gap_start, gap_end in gaps:
        if gap_end - gap_start <= 10000:
            continue
        before = [n for ms, _, n, _ in placed if ms < gap_end]
        after = [n for ms, _, n, _ in placed if ms >= gap_end]
        if before and after and None not in (before[-1], after[0]) and before[-1] == after[0] - 1:
            log.debug("silent %.1f-%.1f: no lyric line is missing there", gap_start / 1000, gap_end / 1000)
            continue
        segments += [seg for seg in transcribe(path, ffmpeg, model, max(0.0, gap_start / 1000 - 1),
                                               (gap_end - gap_start) / 1000 + 2, language) if gap_start <= seg[0] < gap_end]
    return [seg[:3] for seg in sorted(segments)]


Placed = tuple[int, str, int | None, str]  # start (ms), text, its place in the lyrics (None: elsewhere), how it was found


def place(segments: list[tuple[int, int, str]], lyrics: list[str]) -> list[Placed]:
    """What was heard, as lyric lines. First the lines that clearly match, repeats too. Then the lyrics' order helps: a
    line missing between two found ones takes the words misheard there; one or two not heard at all get a guessed time. Other words stay as heard,
    except between two lines that follow each other in the lyrics: those are misheard music."""
    full = [(plain(line), line) for line in lyrics if plain(line)]
    timeline = [(s + (e - s) * k // len(words), w, n) for n, (s, e, text) in enumerate(segments)
                for words in [plain(text).split()] for k, w in enumerate(words)]
    words = [w for _, w, _ in timeline]
    used = [False] * len(words)

    def best_at(j: int, lines: list[tuple[str, str]], stop: int, least: float) -> tuple[float, int, int] | None:
        """The line that fits best from word j on: (fit, its index in `lines`, end word)."""
        best = None
        for i, (wanted, _) in enumerate(lines):
            n = len(wanted.split())
            for end in range(j + max(1, n - 1), min(stop, j + n + 1) + 1):  # Whisper may join or split a word
                match = SequenceMatcher(None, wanted, " ".join(words[j:end]), autojunk=False)
                floor = max(least, best[0] if best else 0)
                if match.quick_ratio() >= floor and (fit := match.ratio()) >= floor:
                    best = (fit, i, end)
        return best

    unique = list(dict(full).items())
    found: list[tuple[int, int, str, str]] = []  # first word, end word, line, how
    j = 0
    while j < len(words):
        best = best_at(j, unique, len(words), 0.7)  # below: misheard
        if best is None or (later := best_at(j + 1, unique, len(words), 0.7)) and later[0] > best[0]:  # a stray word first
            j += 1
            continue
        found.append((j, best[2], unique[best[1]][1], f"{best[0]:.2f}"))
        used[j:best[2]] = [True] * (best[2] - j)
        j = best[2]

    spots: list[int | None] = [None] * len(found)
    order = SequenceMatcher(None, [line for _, line in full], [line for *_, line, _ in found], autojunk=False)
    for a, b, size in order.get_matching_blocks():
        spots[b:b + size] = range(a, a + size)
    out: list[Placed] = [(timeline[j][0], line, spot, how) for (j, _, line, how), spot in zip(found, spots)]
    steps = [b[0] - a[0] for a, b in zip(out, out[1:]) if None not in (a[2], b[2]) and b[2] == a[2] + 1]
    step = round(median(steps)) if steps else 4000

    def fill(first: int, last: int, lo: int, hi: int, since: int, until: int | None) -> None:
        """Lyric lines first..last-1 belong to the words lo..hi-1, between the times since and until (None: the end)."""
        if first >= last:
            return
        fits = [(*fit, j) for j in range(lo, hi) if (fit := best_at(j, full[first:last], hi, 0.6))]
        if fits:
            fit, i, end, j = max(fits, key=lambda f: f[0])
            out.append((timeline[j][0], full[first + i][1], first + i, f"{fit:.2f} by order"))
            used[j:end] = [True] * (end - j)
            fill(first, first + i, lo, j, since, timeline[j][0])
            fill(first + i + 1, last, end, hi, timeline[j][0], until)
        elif until is not None:
            count = last - first
            begin = timeline[lo][0] if lo < hi else max(since + step, until - count * step)
            if count > 2 or until - begin < 1000 * count:  # a longer part was more likely left out by the singer
                return log.debug("not sung, or not heard: %s", [line for _, line in full[first:last]])
            out.extend((begin + (until - begin) * k // count, full[first + k][1], first + k, "estimated") for k in range(count))
            used[lo:hi] = [True] * (hi - lo)

    if found and spots[0] is not None:
        fill(0, spots[0], 0, found[0][0], -step, timeline[found[0][0]][0])
    for (a, spot), (b, following) in zip(zip(found, spots), zip(found[1:], spots[1:])):
        if spot is not None and following is not None:
            fill(spot + 1, following, a[1], b[0], timeline[a[0]][0], timeline[b[0]][0])
            if set(range(spot, following)) <= {n for _, _, n, _ in out}:
                used[a[1]:b[0]] = [True] * (b[0] - a[1])
    if found and spots[-1] is not None:
        fill(spots[-1] + 1, len(full), found[-1][1], len(words), timeline[found[-1][0]][0], None)

    for n, (s, _, text) in enumerate(segments):
        mine = [used[k] for k, (*_, owner) in enumerate(timeline) if owner == n]
        if sum(mine) < len(mine) / 2:
            out.append((s, text, None, "as heard"))
    return sorted(out, key=lambda line: line[0])


def guided(segments: list[tuple[int, int, str]], lyrics: list[str]) -> list[tuple[int, str]]:
    """Timed lines from what Whisper heard, written as the lyric lines they belong to."""
    placed = place(segments, lyrics)
    for ms, text, _, how in placed:
        log.debug("%6.1f %-13s %s", ms / 1000, how, text)
    log.info("%d lines written, %d of them estimated, %d as heard; the lyrics have %d", len(placed),
             sum(how == "estimated" for *_, how in placed), sum(how == "as heard" for *_, how in placed),
             sum(bool(plain(line)) for line in lyrics))
    return [line[:2] for line in placed]


def listen(path: Path, duration: float, ffmpeg: str, model: str) -> list[str]:
    """The different lines sung in the middle of the song."""
    segments = transcribe(path, ffmpeg, model, max(0.0, (duration - SAMPLE) / 2), SAMPLE)
    return list(dict.fromkeys(text for _, _, text, _ in segments))


def plain(text: str) -> str:
    """Lower case, without accents or punctuation, so spelling differences do not count."""
    text = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", text.replace("ς", "σ")).strip()


# Words frequent in English songs and rare in other languages' (not "a", "me", "in", "i": French, Spanish, Italian).
ENGLISH = {"the", "you", "and", "to", "my", "your", "that", "it", "of", "with", "for", "don", "love", "what", "when",
           "be", "this", "all", "just", "can", "know", "like", "baby", "oh", "we", "she", "he"}


def lyrics_language(lyrics: list[str]) -> str:
    """Whisper's language for these lyrics: "el" for Greek, "en" for English, else "auto" (it detects the language)."""
    text = " ".join(lyrics)
    if re.search("[\u0370-\u03ff\u1f00-\u1fff]", text):
        return "el"
    words = plain(text).split()
    return "en" if words and sum(w in ENGLISH for w in words) / len(words) > 0.15 else "auto"


def score(lines: list[str], lyrics: str) -> float:
    """How well the 4 best fitting lines (already `plain`) appear in the lyrics, from 0 to 1: others may be talk."""
    words = plain(re.sub(r"\[[^\]]*\]", " ", lyrics)).split()

    def best(line: str) -> float:
        n = len(line.split())
        return max(SequenceMatcher(None, line, " ".join(words[i:i + n]), autojunk=False).ratio()
                   for i in range(max(1, len(words) - n + 1)))
    return sum(sorted(map(best, lines))[-4:]) / 4


def split_track(stem: str) -> tuple[str, str]:
    """"01 - Song" -> ("01", "Song"); the number is '' when there is none."""
    m = re.match(r"(?:(\d{1,3})\s*[-.)_]\s*|(0\d)\s+)(?=\S)", stem)
    return (m[1] or m[2], stem[m.end():]) if m else ("", stem)


def queries(stem: str, lines: list[str]) -> list[str]:
    """What to search for: the file name, the names in it, then short phrases and words, as titles are often sung."""
    name = split_track(stem)[1]
    parts = [p.strip() for p in re.split(r"[｜|•&,()\[\]\"＂-]| κ | και | στο | στη | at | live ", name)]
    phrases: Counter[str] = Counter()
    single: Counter[str] = Counter()
    for line in lines:
        words = re.sub(r"[^\w'’]+", " ", line.lower()).split()
        single.update({w for w in words if len(w) > 3})
        for n in (2, 3):
            phrases.update({" ".join(words[i:i + n]) for i in range(len(words) - n + 1)
                            if any(len(w) > 3 for w in words[i:i + n])})
    return list(dict.fromkeys([
        re.sub(r"[\W_]+", " ", name).strip(),
        *[p for p in parts if len(plain(p)) > 3 and not re.search(r"\d", p)][:3],
        *sorted(phrases, key=lambda p: (-phrases[p], -len(p)))[:12],
        *sorted(single, key=lambda w: (-single[w], -len(w)))[:6]]))


def fetch(url: str, token: str = "") -> str:
    request = urllib.request.Request(url, headers={"User-Agent": APP_NAME} | ({"Authorization": f"Bearer {token}"} if token else {}))
    log.debug("GET %s", unquote(url))
    for last in (False, False, True):
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                return reply.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code != 429 or last:
                raise
            wait = e.headers.get("Retry-After") or ""
            log.warning("Too many requests, waiting: %s", unquote(url))
            time.sleep(min(int(wait), 20) if wait.isdigit() else 3)  # too many requests
    return ""


def search(query: str) -> list[dict]:
    """LRCLIB's songs that have lyrics."""
    return [song for song in json.loads(fetch(f"{SEARCH}?{urlencode({'q': query})}")) if song.get("plainLyrics")]


def greek_singers(page: str) -> list[str]:
    """Who recorded the song of a stixoi.info page, the first recording first."""
    block = page.partition('id="performances"')[2].partition("</section>")[0]
    if slot := re.search(r'<template id="P:(\w+)"', block):  # the page sends this part last
        block = page.partition(f'id="S:{slot[1]}"')[2].partition("<script")[0]
    names = re.findall(r'🎤</span><span><a[^>]*href="/artists/\d+"[^>]*>(.*?)</a>', block, re.S)
    return [html.unescape(name) for name in names]


def named_in(stem: str, names: list[str]) -> str:
    """The first of the names that the file name has, in its word order there: the site writes the surname first."""
    for name in names:
        words = plain(name).split()
        if words and set(words) <= set(plain(stem).split()):
            return " ".join(sorted(name.split(), key=lambda w: plain(stem).find(plain(w))))
    return ""


def bare(title: str) -> str:
    """The title without "(Live)", "[Remix]" or " - Remastered", for comparing."""
    return plain(re.sub(r"\(.*?\)|\[.*?\]| - .*", "", title)) or plain(title)


def firsts(items: list, key) -> list:
    """Without the later items that have the same key."""
    kept: dict = {}
    for item in items:
        kept.setdefault(key(item), item)
    return list(kept.values())


def ranked(stem: str, found: list[Match]) -> list[Match]:
    """Artists in the file name first, then the best fit, then the order found; each artist and title once, 8 at most."""
    found = [(fit, named_in(stem, [artist]) or artist, title) for fit, artist, title in found]
    found.sort(key=lambda m: (not named_in(stem, [m[1]]), -round(m[0], 2)))
    return firsts(found, lambda m: (plain(m[1]), bare(m[2])))[:8]


def match_greek(stem: str, lines: list[str], sung: list[str]) -> list[Match]:
    """Like `matches`, on stixoi.info, which searches inside the lyrics."""
    from tc_media_player.player_window import parse_stixoi_search, parse_stixoi_song  # it imports this module

    four = [line for line in lines if plain(line) in sung[:4]]
    repeated = [q for q in queries(stem, lines) if any(q in line.lower() for line in lines)][:2]
    seen: set[str] = set()
    found: list[Match] = []
    for query in (" ".join(four), max(four, key=len), *repeated):
        hits = parse_stixoi_search(fetch(f"{GREEK}/search?{urlencode({'q': query, 'scope': 'songs'})}"))
        for href, title, credits in [h for h in hits[:4] if h[0] not in seen]:
            seen.add(href)
            page = fetch(GREEK + href)
            fit = score(sung, parse_stixoi_song(page))
            if fit >= MATCH:
                singers = greek_singers(page)
                writers = re.split(r"\s*[·,]\s*", re.sub(r"\d{4}$", "", credits))
                # a writer named in the file name is probably the one singing
                found += [(fit, artist, title) for artist in [*singers, *(w for w in writers if named_in(stem, [w]))] or [""]]
        if found:
            break
    return found


def match_genius(stem: str, sung: list[str], lines: list[str], token: str) -> list[Match]:
    """Like `matches`: Genius searches inside lyrics but does not return them, so LRCLIB's decide."""
    def hits(query: str) -> list[tuple[str, str]]:
        found = json.loads(fetch(f"{GENIUS}?{urlencode({'q': query})}", token))["response"]["hits"]
        return [(h["result"]["primary_artist"]["name"], h["result"]["title"]) for h in found if h["type"] == "song"]

    votes: Counter[str] = Counter()
    heard_in: Counter[tuple[str, str]] = Counter()
    for line in [line for line in lines if plain(line) in sung[:6]]:  # one by one: a misheard line spoils a joined search
        found = hits(line)[:5]
        heard_in.update(found)
        votes.update({bare(title) for _, title in found} - {""})
    for wanted, _ in votes.most_common(4):
        # the best known first; a title like "Kiss" only finds other songs, so then those with the most lines
        versions = [hit for hit in [*hits(wanted), *(h for h, _ in heard_in.most_common())] if bare(hit[1]) == wanted]
        versions = firsts(versions, lambda hit: plain(hit[0]))
        versions.sort(key=lambda hit: not named_in(stem, [hit[0]]))
        confirmed: list[Match] = []
        for artist, title in versions[:5]:
            lead = plain(re.split(r" and | & |, | feat", artist)[0])  # "Prince and the Revolution" is just Prince there
            fit = max((score(sung, s["plainLyrics"]) for s in search(f"{wanted} {lead}")), default=0)
            if fit >= MATCH:
                confirmed.append((fit, artist, re.sub(r"\s*[(\[].*", "", title).strip('"“” ') or title))
        if confirmed:
            return confirmed
    return []


def matches(stem: str, lines: list[str], genius_token: str = "") -> list[Match]:
    """The songs and singers that clearly fit these lines, the likeliest first."""
    sung = sorted({p for p in map(plain, lines) if len(p.split()) > 3}, key=lambda p: (-len(p), p))[:10]
    if len(sung) < 4:
        return []
    if sum(bool(re.search("[α-ω]", line)) for line in sung) >= 4:
        if found := match_greek(stem, lines, sung):
            return ranked(stem, found)
    elif genius_token:
        return ranked(stem, match_genius(stem, sung, lines, genius_token))
    seen: set[int] = set()
    for query in queries(stem, lines):
        found = [s for s in search(query) if s["id"] not in seen]
        seen.update(s["id"] for s in found)
        song = max(found, key=lambda s: score(sung, s["plainLyrics"]), default=None)
        if song and score(sung, song["plainLyrics"]) >= MATCH:
            title = song["trackName"]  # its longest word finds the original when a cover has a longer title
            others = {s["id"]: s for q in (title, max(re.findall(r"\w+", title) or [title], key=len)) for s in search(q)}
            listed = Counter(s["artistName"] for s in others.values())
            same = sorted([song, *others.values()], key=lambda s: -listed[s["artistName"]])  # the most listed first
            return ranked(stem, [(fit, s["artistName"], s["trackName"].strip('"“” ')) for s in same
                                 if (fit := score(sung, s["plainLyrics"])) >= MATCH])
    return []


def song_path(path: Path, artist: str, title: str) -> Path:
    """`01 - Artist - Title.mp3` in the same folder, keeping the track number the file has."""
    name = " - ".join(filter(None, (split_track(path.stem)[0], artist, title)))
    return path.with_name(re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:180].strip(" .") + path.suffix)


def write_names(path: Path, names: dict[str, list[str]]) -> dict[str, list[str]]:
    """Set the artist and title tags ([] removes one); returns the old ones. Raises when the format has no such tags."""
    audio = mutagen.File(path, easy=True)
    if audio is None:
        raise ValueError("unsupported tag format")
    if audio.tags is None:
        audio.add_tags()
    old = {key: list(audio.get(key, [])) for key in names}
    for key, value in names.items():
        if value:
            audio[key] = value
        elif key in audio:
            del audio[key]
    audio.save()
    return old
