# M3U playlists and network streams: design

## Intent
Open IPTV channel lists such as `https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8`
(2,181 `#EXTINF` entries, mostly HLS URLs, grouped by country), plus local `.m3u`/`.m3u8` files and single
stream URLs.

## Goals / non-goals
- Goals: open a URL (Ctrl+U) or local `.m3u`/`.m3u8` (F3 in TC, Open dialog, CLI); play URL entries; find a
  channel among thousands with a filter box.
- Non-goals: channel logos, EPG, group tree, `.pls`, Twitch/YouTube pages (need yt-dlp), dropping links from
  a browser.
- Anti-goal: auto-skipping dead channels (could run through dozens in a row).

## Approaches
1. **Extend the existing playlist (picked).** Entries become `Path | str` (str = URL); one window, one panel.
2. Separate IPTV window with a group tree: second UI for the same job. Rejected.
3. Hand the list URL to FFmpeg: plays one channel at best. Rejected.

## Design
- `__init__.py`: `PLAYLIST_EXTENSIONS = ("m3u", "m3u8")`, kept out of `MEDIA_EXTENSIONS` so folder playlists
  don't pick up `.m3u` files. Detect string: `(MULTIMEDIA & (...media...)) | EXT="M3U" | EXT="M3U8"`, so TC
  offers the plugin for lists in either Lister mode.
- `parse_m3u(text, base) -> list[(location, name, group)]`: pure function. Ignores `#` lines except `#EXTINF`
  (name after the comma, `group-title` attribute). Relative entries are resolved against `base` (folder `Path`
  or URL); URL entries stay `str`, local ones become `Path`.
- `load_file(target)` (TC, CLI, Open dialog, Ctrl+U, drop) decides:
  - URL ending `.m3u`/`.m3u8` → download with the existing `QNetworkAccessManager`, then as below.
  - local `.m3u`/`.m3u8` → read with the existing encoding fallback.
  - list text containing `#EXT-X-` is an HLS stream → play it as one entry; otherwise load it as the playlist
    and play entry 1.
  - other URL → play as a single stream; local media → unchanged (folder playlist).
  - Only the latest list download counts; a slower earlier one is dropped.
- Playing a URL skips resume, lyrics, sidecar subtitles and folder scanning. Snapshot names the PNG after the
  channel name. Window title and status show the channel name. An unplayable entry shows "Cannot play" (already
  there).
- Playlist panel: shows names (the group as a tooltip); a filter line above it hides rows whose name or group
  doesn't contain the text.
- Ctrl+U: "Open URL" input box, plus a toolbar button.

## Left to the builder
Exact widget placement and the helper for "is this a URL".

## Tests
`parse_m3u` on a sample with EXTINF/groups/relative paths; detect string; opening a local `.m3u` (WAV entries)
fills the playlist and plays; an `#EXT-X-` list is played as one stream; filter hides rows.
