"""CLI and Total Commander Lister host entrypoint."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# TC launches this file as a script, so make the package importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PyQt6.QtWidgets import QApplication  # noqa: E402

from tc_media_player import APP_NAME, __version__  # noqa: E402
from tc_media_player.ipc_server import TcIpcServer  # noqa: E402
from tc_media_player.player_window import PlayerWindow  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="tc-media-player", description="Total Commander video/audio player")
    parser.add_argument("file", nargs="?", default="", help="Media file to play")
    parser.add_argument("--parent-hwnd", type=int, default=0, help="HWND to dock into (set by the WLX bridge)")
    parser.add_argument("--flags", type=int, default=0, help="Total Commander ShowFlags")
    parser.add_argument("--ipc-pipe", default="", help="Named pipe used by the WLX bridge")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)

    window = PlayerWindow(parent_hwnd=args.parent_hwnd)
    window.show()

    ipc = TcIpcServer(pipe_name=args.ipc_pipe, parent=window)
    ipc.load_file_requested.connect(window.load_file)
    ipc.command_requested.connect(window.handle_tc_command)
    ipc.resize_requested.connect(window.handle_tc_resize)
    ipc.close_requested.connect(app.quit)
    ipc.start()

    if args.file:
        window.load_file(args.file)
    code = app.exec()
    ipc.stop()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
