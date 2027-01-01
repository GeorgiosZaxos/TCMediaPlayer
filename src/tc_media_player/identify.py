"""Finds a song's artist and title: Whisper writes down some sung lines, which are matched with the
lyrics on stixoi.info for Greek songs, and on LRCLIB for the rest, which Genius finds by their lyrics."""

from __future__ import annotations

import html
import json
import re
import subprocess
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlencode

import mutagen

from tc_media_player import APP_NAME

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
    return [seg for seg in found if seg[3] == main]


def transcribe_song(path: Path, ffmpeg: str, model: str, duration: float, language: str = "auto") -> list[tuple[int, int, str]]:
    """The whole song. Whisper sometimes returns nothing for a stretch it did hear, so a silent stretch of more than
    10 s after the first line is listened to again on its own. A known `language` skips detection: same words, ~30% faster."""
    segments = transcribe(path, ffmpeg, model, language=language)
    if not segments:
        return []
    language = segments[0][3]
    starts = [begin for begin, *_ in segments[1:]] + [round(duration * 1000)]
    for (_, gap_start, *_), gap_end in zip(list(segments), starts):
        if gap_end - gap_start > 10000:
            segments += [seg for seg in transcribe(path, ffmpeg, model, max(0.0, gap_start / 1000 - 1),
                                                   (gap_end - gap_start) / 1000 + 2, language) if gap_start <= seg[0] < gap_end]
    return [seg[:3] for seg in sorted(segments)]


def guided(segments: list[tuple[int, int, str]], lyrics: list[str]) -> list[tuple[int, str]]:
    """Timed lines from what Whisper heard, written as the lyric lines they match (repeats too); what matches
    no lyric line stays as heard."""
    lines = list({plain(line): line for line in lyrics if plain(line)}.items())
    timeline = [(s + (e - s) * k // len(words), w, n) for n, (s, e, text) in enumerate(segments)
                for words in [plain(text).split()] for k, w in enumerate(words)]
    words = [w for _, w, _ in timeline]
    out: list[tuple[int, str]] = []
    covered = [0] * len(segments)  # words of each segment that are in a lyric line

    def best_at(j: int) -> tuple[float, str, int] | None:
        """The lyric line that fits best from word j on: (fit, line, end word)."""
        best = None
        for wanted, line in lines:
            n = len(wanted.split())
            for end in range(j + max(1, n - 1), min(len(words), j + n + 1) + 1):  # Whisper may join or split a word
                match = SequenceMatcher(None, wanted, " ".join(words[j:end]), autojunk=False)
                if match.quick_ratio() >= 0.7 and (fit := match.ratio()) >= max(0.7, best[0] if best else 0):  # below: misheard
                    best = (fit, line, end)
        return best

    j = 0
    while j < len(words):
        best = best_at(j)
        if best is None or (later := best_at(j + 1)) and later[0] > best[0]:  # a stray word before the line
            j += 1
            continue
        out.append((timeline[j][0], best[1]))
        for k in range(j, best[2]):
            covered[timeline[k][2]] += 1
        j = best[2]
    out += [(s, text) for n, (s, _, text) in enumerate(segments) if covered[n] < len(plain(text).split()) / 2]
    return sorted(out)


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
    for last in (False, False, True):
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                return reply.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code != 429 or last:
                raise
            wait = e.headers.get("Retry-After") or ""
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
