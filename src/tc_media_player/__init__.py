"""Total Commander Lister (WLX64) video/audio player built with Python 3.13 + PyQt6."""

APP_NAME = "TCMediaPlayer"
__version__ = "1.3.1"

# FFmpeg (Qt Multimedia backend) demuxes far more, but these are what TC should hand us.
VIDEO_EXTENSIONS = (
    "mp4 m4v mkv webm avi mov wmv asf flv f4v mpg mpeg mpe m2v vob ts m2ts mts 3gp 3g2 "
    "ogv divx xvid rm rmvb dv mxf nut y4m"
).split()
AUDIO_EXTENSIONS = (
    "mp3 flac wav ogg oga opus m4a m4b aac wma ape wv mka ac3 dts eac3 aiff aif aifc "
    "amr au caf mp2 mpc tta spx ra mid midi"
).split()
MEDIA_EXTENSIONS = tuple(VIDEO_EXTENSIONS + AUDIO_EXTENSIONS)
PLAYLIST_EXTENSIONS = ("m3u", "m3u8")  # kept out of MEDIA_EXTENSIONS so folder playlists skip them


def build_tc_detect_string() -> str:
    """Total Commander ListGetDetectString expression for every supported extension."""
    # MULTIMEDIA: TC's Lister opens media files in multimedia mode and only tries plugins that declare it there.
    # Playlists are also ORed in outside it, so they match whichever Lister mode TC opens them in.
    media = " | ".join(f'EXT="{ext.upper()}"' for ext in MEDIA_EXTENSIONS + PLAYLIST_EXTENSIONS)
    return f"(MULTIMEDIA & ({media}))" + "".join(f' | EXT="{ext.upper()}"' for ext in PLAYLIST_EXTENSIONS)
