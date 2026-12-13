"""Named-pipe listener for JSON commands sent by the native TCMediaPlayer.wlx64 bridge."""

from __future__ import annotations

import ctypes
import json
import os
import threading
from ctypes import wintypes

from PyQt6.QtCore import QObject, pyqtSignal

ERROR_PIPE_CONNECTED = 535


class TcIpcServer(QObject):
    load_file_requested = pyqtSignal(str)
    command_requested = pyqtSignal(int, int)
    resize_requested = pyqtSignal(int, int)
    close_requested = pyqtSignal()

    def __init__(self, pipe_name: str = "", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.pipe_name = pipe_name.strip()
        self._stop_event = threading.Event()

    def start(self) -> None:
        if self.pipe_name and os.name == "nt":
            threading.Thread(target=self._run_named_pipe_loop, name="TCMediaPlayer-IPC", daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()

    def dispatch_message(self, raw_line: str) -> None:
        try:
            msg = json.loads(raw_line)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
            return
        cmd = str(msg.get("cmd", "")).upper()
        if cmd == "LOAD_FILE" and msg.get("path"):
            self.load_file_requested.emit(str(msg["path"]))
        elif cmd == "SEND_COMMAND":
            self.command_requested.emit(int(msg.get("command", 0)), int(msg.get("parameter", 0)))
        elif cmd == "RESIZE":
            self.resize_requested.emit(int(msg.get("width", 0)), int(msg.get("height", 0)))
        elif cmd == "CLOSE":
            self.close_requested.emit()

    def _run_named_pipe_loop(self) -> None:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateNamedPipeW.restype = wintypes.HANDLE
        invalid = wintypes.HANDLE(-1).value
        prefix = "\\\\.\\pipe\\"
        full_pipe = self.pipe_name if self.pipe_name.startswith(prefix) else prefix + self.pipe_name
        while not self._stop_event.is_set():
            # PIPE_ACCESS_INBOUND, byte mode, blocking, up to 4 instances
            h_pipe = kernel32.CreateNamedPipeW(full_pipe, 0x1, 0, 4, 4096, 16384, 250, None)
            if h_pipe == invalid:
                self._stop_event.wait(0.25)
                continue
            try:
                if not kernel32.ConnectNamedPipe(h_pipe, None) and kernel32.GetLastError() != ERROR_PIPE_CONNECTED:
                    continue
                buf = ctypes.create_string_buffer(8192)
                read = wintypes.DWORD(0)
                acc = bytearray()
                while kernel32.ReadFile(h_pipe, buf, len(buf), ctypes.byref(read), None) and read.value:
                    acc.extend(buf.raw[: read.value])
                    while b"\n" in acc:
                        line, _, rest = acc.partition(b"\n")
                        acc = bytearray(rest)
                        self.dispatch_message(line.decode("utf-8", errors="replace"))
            finally:
                kernel32.DisconnectNamedPipe(h_pipe)
                kernel32.CloseHandle(h_pipe)
