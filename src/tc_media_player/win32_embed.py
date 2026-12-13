"""Win32 helpers for docking the PyQt6 player inside Total Commander's Lister HWND."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget

GWL_STYLE = -16
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
WM_KEYDOWN = 0x0100
VK_ESCAPE = 0x1B


def is_valid_hwnd(hwnd: int) -> bool:
    if os.name != "nt" or hwnd <= 0:
        return False
    return bool(ctypes.windll.user32.IsWindow(wintypes.HWND(hwnd)))


def get_hwnd_client_size(hwnd: int) -> tuple[int, int]:
    """`(width, height)` in physical pixels of a window's client area."""
    rect = wintypes.RECT()
    if is_valid_hwnd(hwnd) and ctypes.windll.user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return (max(1, rect.right - rect.left), max(1, rect.bottom - rect.top))
    return (900, 600)


def embed_widget_into_hwnd(widget: QWidget, parent_hwnd: int) -> bool:
    """Reparent a top-level widget as a WS_CHILD of the plugin's host window."""
    if not is_valid_hwnd(parent_hwnd):
        return False
    widget.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Widget)
    child = wintypes.HWND(int(widget.winId()))
    user32 = ctypes.windll.user32
    style = user32.GetWindowLongW(child, GWL_STYLE)
    # GetWindowLongW returns a signed int; mask to 32 bits so clearing WS_POPUP cannot overflow.
    style = ((style & 0xFFFFFFFF) & ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME)) | WS_CHILD | WS_VISIBLE
    user32.SetWindowLongW(child, GWL_STYLE, style)
    user32.SetParent(child, wintypes.HWND(parent_hwnd))
    width, height = get_hwnd_client_size(parent_hwnd)
    user32.SetWindowPos(child, None, 0, 0, width, height, SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    dpr = widget.devicePixelRatioF()  # Qt geometry is logical; the Win32 size is physical
    widget.setGeometry(0, 0, round(width / dpr), round(height / dpr))
    return True


def sync_embedded_geometry(widget: QWidget, parent_hwnd: int, width: int = 0, height: int = 0) -> None:
    if not is_valid_hwnd(parent_hwnd):
        return
    if width <= 0 or height <= 0:
        width, height = get_hwnd_client_size(parent_hwnd)
    ctypes.windll.user32.SetWindowPos(
        wintypes.HWND(int(widget.winId())), None, 0, 0, width, height, SWP_NOZORDER | SWP_NOACTIVATE
    )


def notify_parent_close(parent_hwnd: int) -> None:
    """Forward Escape to the Lister so TC closes it."""
    if is_valid_hwnd(parent_hwnd):
        ctypes.windll.user32.PostMessageW(wintypes.HWND(parent_hwnd), WM_KEYDOWN, VK_ESCAPE, 0)
