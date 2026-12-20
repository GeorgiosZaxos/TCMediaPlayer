# TCMediaPlayer: a video/audio Lister plugin for Total Commander

A Total Commander Lister plugin (`WLX64`) and standalone player built with **Python 3.13** and **PyQt6**.
Press **F3** (Lister) or **Ctrl+Q** (Quick View) on a media file to play it inside Total Commander.

Playback uses Qt Multimedia's **FFmpeg backend**, which ships inside the PyQt6 wheel, so no codec packs or
VLC are needed. It plays almost every common container and codec: MKV, MP4, AVI, MOV, WebM, WMV, TS, FLV,
MPEG, OGV, MP3, FLAC, WAV, Opus, AAC, WMA, APE, WavPack, AC3/DTS and more. To change which extensions
TC sends to the plugin, edit `MEDIA_EXTENSIONS` in `src/tc_media_player/__init__.py` and rebuild.

## Features

- Play/pause/stop, click-to-seek bar, time display
- Folder playlist (every media file next to the opened one): next/previous, shuffle, loop off/one/all, auto-advance;
  **Clear** in the playlist panel empties it
- `.m3u`/`.m3u8` playlists, local or from a URL (e.g. IPTV channel lists), with `#EXTINF` names and a filter box
  that matches name or `group-title`; network streams (http, https, rtsp, HLS, ...) via **Ctrl+U**. Some IPTV
  servers refuse FFmpeg's user agent or are offline: those entries show "Cannot play", press N for the next
- Volume and mute; speed from 0.25× to 4×
- Choose the audio track; embedded subtitle tracks, or `.srt`/`.ass`/`.ssa` files next to the video
- Download subtitles (**Ctrl+V**): searches OpenSubtitles, Podnapisi, Addic7ed, Gestdown and more at once via
  [subliminal](https://github.com/Diaoul/subliminal), best matches first; saved as `Movie.en.srt` next to the video
  (never overwriting an existing file) and shown at once
- Frame step, aspect modes (fit / crop / stretch), fullscreen
- Save the current frame as a PNG in your Pictures folder
- Media info (all metadata tags)
- Cover art, or title/artist/album, for audio files; fullscreen for audio too
- Lyrics, synced line by line when timed: from a `.lrc`/`.txt` next to the song, the song's tags, or an
  online search on [LRCLIB](https://lrclib.net) (sends artist/title); Greek titles LRCLIB lacks come from
  [stixoi.info](https://stixoi.info) (plain text; automatic only on an exact title match, Y lets you pick).
  Found lyrics are saved as `.lrc` and
  into the song's tags, never over existing ones, except that timed lyrics replace plain ones (a plain `.lrc`
  is kept as `.lrc.bak`). For songs with plain lyrics a matching timed version is looked up on LRCLIB
- Resumes long files where you stopped; remembers volume
- Drag and drop, Open dialog, standalone use outside TC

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
| V / Ctrl+V | Cycle subtitles (toggles an external subtitle file) / download subtitles |
| Z / X | Show external subtitles 0.25 s earlier / later (resets with each file) |
| Y | Search lyrics |
| T | Sync plain lyrics: restarts the song, then press T as each line starts (← to redo, Esc cancels) |
| L / H / Ctrl+L | Loop mode / shuffle / playlist panel |
| I | Media info |
| Ctrl+O / Ctrl+U | Open file / open URL (stream or playlist) |
| G | TV guide grid for the channels shown in the playlist panel (from the list's `x-tvg-url`) |
| Esc | Leave fullscreen, or close the Lister |

## Architecture

```
Total Commander ── F3 / Ctrl+Q ──► TCMediaPlayer.wlx64   (native_bridge/tc_media_wlx.c)
                                     │ creates a child window, starts:
                                     │ pythonw main.py --parent-hwnd H --ipc-pipe P file
                                     ▼
                      src/tc_media_player/main.py ─ player_window.py (QMediaPlayer + QVideoWidget)
                                     ├ win32_embed.py  docks the Qt window into H
                                     └ ipc_server.py   named pipe: LOAD_FILE (TC next/prev), RESIZE, CLOSE
```

## Open in PyCharm

1. Unzip and open the `TCMediaPlayer` folder.
2. Create the interpreter **Python 3.13 (TCMediaPlayer)** as a virtualenv in `.venv`, then run:
   ```
   .venv\Scripts\pip install -e ".[dev]"
   ```
3. Run configurations:
   - **Run Player**: the standalone player
   - **Run Tests**: pytest
   - **Build TC WLX64 Plugin**: builds `dist\TCMediaPlayer\` and `dist\TCMediaPlayer_x64_TC_Plugin.zip`

## Build and install into Total Commander

The DLL needs a C compiler. MSVC is not on PATH by default, so build from a shell that has it:

```
cmd /c "\"C:\Program Files (x86)\Microsoft Visual Studio\<ver>\BuildTools\VC\Auxiliary\Build\vcvars64.bat\" && .venv\Scripts\python.exe scripts\build_wlx.py --arch x64 --package"
```

MinGW-w64 `gcc` on PATH also works. The build writes `tc_media_player.ini` next to the DLL. That file points
at this project's `.venv\Scripts\pythonw.exe` and `src\tc_media_player\main.py`, so keep the project where it is
(or edit the INI).

Install it in either of two ways:
- **On any PC:** open `dist\TCMediaPlayer_x64_TC_Plugin.zip` in TC and confirm the plugin install. Then run
  `setup.cmd` once in the plugin folder: it creates a `.venv` there and installs PyQt6, mutagen and subliminal
  (needs Python 3.13+). If TC lives under Program Files, run it as administrator.
- **This PC, from the project:** Configuration → Options → Plugins → Lister plugins → Add, and select
  `dist\TCMediaPlayer\TCMediaPlayer.wlx64`.

Either way, move TCMediaPlayer above TC's built-in `mmedia` in the Lister plugin list, or mmedia keeps
opening media files.

## Standalone Windows app

Outside Total Commander, the player also runs without Python installed:

```
.venv\Scripts\python.exe -m pip install pyinstaller
.venv\Scripts\python.exe scripts\build_exe.py
```

This makes `dist\exe\TCMediaPlayer\TCMediaPlayer.exe` (about 135 MB with Qt and FFmpeg). Copy the whole
`TCMediaPlayer` folder; open files by drag and drop, Ctrl+O, or "Open with".

## Not included

- Equalizer and audio filters: Qt Multimedia has no API for them
- Android: PyQt6 does not run there
