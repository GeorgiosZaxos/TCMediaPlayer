"""Build a standalone Windows player (no Python needed): dist/exe/TCMediaPlayer/TCMediaPlayer.exe."""

from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent

PyInstaller.__main__.run([
    str(ROOT / "src/tc_media_player/main.py"),
    "--noconfirm",
    "--windowed",
    "--name", "TCMediaPlayer",
    "--paths", str(ROOT / "src"),
    "--distpath", str(ROOT / "dist/exe"),
    "--workpath", str(ROOT / "build/exe"),
    "--specpath", str(ROOT / "build/exe"),
    # subliminal finds its subtitle sites and babelfish its language codes through package entry points
    "--copy-metadata", "subliminal",
    "--copy-metadata", "babelfish",
    "--collect-submodules", "subliminal",
    "--collect-submodules", "babelfish",
    "--collect-data", "subliminal",
    "--collect-data", "babelfish",
    "--collect-data", "guessit",
])
