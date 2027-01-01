# TCMediaPlayer

A video/audio Lister plugin (`WLX64`) for Total Commander, and a standalone player, built with **Python 3.13**
and **PyQt6**. Press **F3** (Lister) or **Ctrl+Q** (Quick View) on a media file to play it inside Total Commander.

It plays almost every common format (MKV, MP4, AVI, WebM, TS, MP3, FLAC, Opus, APE, AC3, DTS, ...) with no codec
packs or VLC: Qt's FFmpeg backend ships inside the PyQt6 wheel.

## Install

**Total Commander, any PC** (needs Python 3.13+)

1. Open `TCMediaPlayer_x64_TC_Plugin.zip` ([how to build it](#build)) in TC and confirm the plugin install.
2. Press F3 on a media file: the plugin starts `setup.cmd` in a console window, which installs the Python packages
   into a `.venv` in the plugin folder (asking for administrator rights if that folder is under Program Files).
   Press F3 again when it says "TCMediaPlayer is ready". Needs Python 3.13+; you can also run `setup.cmd` yourself.
3. In TC's Lister plugin list, move TCMediaPlayer above the built-in `mmedia`, or mmedia keeps opening media files.

**Standalone, no Python needed:** copy the whole `dist\exe\TCMediaPlayer` folder ([how to build it](#build)) and run
`TCMediaPlayer.exe`. Open files by drag and drop, Ctrl+O, or "Open with".

## Features

**Playback**
- Click-to-seek bar, frame step, speed 0.25× to 4×, aspect modes (fit / crop / stretch), fullscreen
- Video zoom 100% to 400% in 25% steps; the bottom of the picture stays in view so subtitles do too
- Audio track choice, media info, and saving the current frame as a PNG in your Pictures folder
- Resumes long files where you stopped; remembers volume

**Playlists and streams**
- Plays the rest of the folder: next/previous, shuffle, loop off/one/all; **Clear** in the playlist panel empties it
- `.m3u`/`.m3u8` lists, local or from a URL (e.g. IPTV), sorted by name, with a filter on name or `group-title`, and a TV guide;
  a new list starts with the first entry the filter shows
- **Live TV** menu of playlist sources: by default [Free-TV](https://github.com/Free-TV/IPTV) (every country; type
  one, e.g. Greece, in the playlist filter), [iptv-org](https://github.com/iptv-org/iptv) Europe and North America,
  and [IPTV Nexus](https://github.com/dearbulut/iptv) (all working channels, Greek-language, and 14 European
  countries plus the USA), then [Pluto TV and Samsung TV Plus](https://github.com/BuddyChewChew/app-m3u-generator)
  for Germany, UK, France, Italy, Spain and the USA, and [free-us-tv](https://github.com/Smore10/free-us-tv)
  (US Pluto, Samsung, Plex and Roku in one list), then Greek lists from
  [skarveem](https://github.com/skarveem/greek-iptv) (with TV guide), [xbaladis](https://github.com/xbaladis/greek-iptv-list)
  (extensive) and [sainiok](https://github.com/sainiok/Greek-iptv-list) (sports), and English TV from
  [daedalus317](https://github.com/daedalus317/iptv-playlist) (with TV guide), and
  [free-iptv](https://github.com/bstillitano/free-iptv) (Australia, UK, US and Malta, with TV guide),
  and Xumo (with TV guide) and Roku from [IPTV-Scraper-Zilla](https://github.com/abusaeeidx/IPTV-Scraper-Zilla). **Edit sources…** opens `%APPDATA%\TCMediaPlayer\live_tv.json`, a list of
  `{"name": ..., "url": ...}` entries; a url may also be a local `.m3u` file, and an optional `"epg": ...` TV guide URL
  replaces the one the list names. Changes apply the next time the menu opens
- Network streams (http, https, rtsp, HLS, ...); the channel's name shows in red before its address at the top. An entry that shows "Cannot play" is offline or refuses FFmpeg's
  user agent; press N for the next

**Subtitles**
- Embedded tracks and every `.srt`/`.ass`/`.ssa` file next to the video, all in the Subs menu; files get
  adjustable delay. Non-UTF-8 files are read in their detected codepage (Greek, Cyrillic, ...), else Windows-1252
- Download from OpenSubtitles, Podnapisi, Addic7ed, Gestdown and more via
  [subliminal](https://github.com/Diaoul/subliminal); saved as `Movie.en.srt`, never over an existing file

**Music**
- Cover art, or title/artist/album; timed lyrics light the line being sung and fade the lines already sung
- Lyrics from a `.lrc`/`.txt` next to the song or its tags, else searched online by artist/title on
  [LRCLIB](https://lrclib.net), then [stixoi.info](https://stixoi.info) for Greek titles (untimed)
- Timed lyrics follow the song; plain ones are upgraded when LRCLIB has a matching timed version, or sync them
  yourself with T
- Transcribe button: listens to the whole song with Whisper (the model chosen for W; about a minute for a
  3-minute song on a fast CPU) and saves everything it hears as timed lyrics. When the song has lyrics (find them
  first with Y if needed), each line heard is written as the lyric line it matches, choruses repeats included, and
  lines misheard or missed between two known ones are filled in from the order of the lyrics (their time may be an
  estimate); anything else keeps Whisper's words. Greek or English lyrics also make Whisper start in that language
  (about 30% faster). Asks before replacing saved lyrics
- Found lyrics are saved as `.lrc` and in the song's tags. Automatically, only timed lyrics replace plain ones; a
  manual search (Y) asks before overwriting. A replaced `.lrc` is kept as `.lrc.bak`; replaced tags are not
- Identify a song (W): listens to 90 seconds, matches four sung lines with the lyrics on stixoi.info (Greek)
  or LRCLIB and renames the file to
  `01 - Artist - Title.mp3`, with tags. Without a clear match nothing changes; with several you choose from a
  ranked list. Needs a full ffmpeg (with the whisper
  filter) on the PATH and a [Whisper model](https://huggingface.co/ggerganov/whisper.cpp). Only text is sent, never audio.
  For songs that are not Greek, put a free [Genius](https://genius.com/api-clients) access token in
  `%APPDATA%\TCMediaPlayer\genius_token.txt`

**Log**
- `%APPDATA%\TCMediaPlayer\TCMediaPlayer.log`: right-click the status text to open it or to choose how much it tells.
  Errors only, Warnings, Steps (normal: each step and its time) or Everything (debug: every line heard, how well it
  fits, every lyrics search). The choice is kept; the file is renamed to `.log.1` at 2 MB

Button icons: [Lucide](https://lucide.dev) (ISC license).

Not included: equalizer and audio filters (Qt Multimedia has no API for them), Android (PyQt6 does not run there).

## Keyboard

| Key | Action |
|---|---|
| Space / K | Play / pause |
| ← / → | Seek 5 s (Shift: 30 s, Ctrl: 60 s) |
| ↑ / ↓, mouse wheel | Volume (the wheel scrolls when over the lyrics) |
| 0–9 | Jump to 0 %–90 % |
| Home / End | Start / end |
| , / . | Previous / next frame (pauses) |
| [ / ] / Backspace | Slower / faster / normal speed |
| N, PgDn / P, PgUp | Next / previous file |
| S / Ctrl+S | Stop / save frame |
| Delete | Delete the file and its subtitles/lyrics (asks first) |
| M | Mute |
| F, Enter, double-click | Fullscreen |
| A / Ctrl+A | Cycle aspect / audio track menu |
| + / - , Ctrl+wheel | Zoom the video in / out |
| V / Ctrl+V | Next subtitles: off, embedded tracks, files / download subtitles |
| Z / X | Show external subtitles 0.25 s earlier / later (resets with each file) |
| Y | Search lyrics (asks before overwriting saved ones) |
| W / Ctrl+Z | Identify the song and rename the file / undo it |
| T | Sync plain lyrics: restarts the song, then press T as each line starts (← to redo, Esc cancels) |
| L / H / Ctrl+L | Loop mode / shuffle / playlist panel |
| I | Media info |
| Ctrl+O / Ctrl+U | Open file / open URL (stream or playlist) |
| G | TV guide grid for the channels shown in the playlist panel (from the source's `epg`, else the list's `x-tvg-url`); its box filters channels by name |
| Esc | Leave fullscreen, or close the Lister |

## Development

```
py -3.13 -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\python -m pytest
```

In PyCharm, the run configurations are **Run Player**, **Run Tests** and **Build TC WLX64 Plugin**.
To change which extensions TC sends to the plugin, edit `MEDIA_EXTENSIONS` in `src/tc_media_player/__init__.py`
and rebuild.

### Build

**Plugin:** needs a C compiler, either MinGW-w64 `gcc` on PATH or MSVC from its own shell:

```
cmd /c "\"C:\Program Files (x86)\Microsoft Visual Studio\<ver>\BuildTools\VC\Auxiliary\Build\vcvars64.bat\" && .venv\Scripts\python.exe scripts\build_wlx.py --arch x64 --package"
```

This makes `dist\TCMediaPlayer_x64_TC_Plugin.zip` and `dist\TCMediaPlayer\`. To use the plugin straight from the
project, add `dist\TCMediaPlayer\TCMediaPlayer.wlx64` in TC under Configuration → Options → Plugins → Lister plugins.
Its `tc_media_player.ini` points at this project's `.venv` and `src`, so edit it if you move the project.

**Standalone app** (about 135 MB with Qt and FFmpeg), written to `dist\exe\TCMediaPlayer\`:

```
.venv\Scripts\python.exe -m pip install pyinstaller
.venv\Scripts\python.exe scripts\build_exe.py
```

### Architecture

```
Total Commander ── F3 / Ctrl+Q ──► TCMediaPlayer.wlx64   (native_bridge/tc_media_wlx.c)
                                     │ creates a child window, starts:
                                     │ pythonw main.py --parent-hwnd H --ipc-pipe P file
                                     ▼
                      src/tc_media_player/main.py ─ player_window.py (QMediaPlayer + QVideoWidget)
                                     ├ win32_embed.py  docks the Qt window into H
                                     └ ipc_server.py   named pipe: LOAD_FILE (TC next/prev), RESIZE, CLOSE
```
