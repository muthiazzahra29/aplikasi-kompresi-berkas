"""Titik masuk aplikasi: ``python main.py``."""
from __future__ import annotations

import sys

MIN_PYTHON = (3, 10)


def enable_dpi_awareness() -> bool:
    """Aktifkan DPI awareness di Windows agar teks tidak buram di layar HiDPI.

    Harus dipanggil SEBELUM jendela Tk dibuat. Aman di platform lain atau bila API tidak tersedia;
    mengembalikan True hanya bila pengaturan benar-benar diterapkan.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
    except ImportError:
        return False
    try:
        windll = ctypes.windll
    except AttributeError:
        return False
    try:
        windll.shcore.SetProcessDpiAwareness(2)  # per-monitor; 0x80070005 bila sudah diatur: tidak masalah
        return True
    except (AttributeError, OSError):
        pass
    try:
        return bool(windll.user32.SetProcessDPIAware())  # Windows lama
    except (AttributeError, OSError):
        return False


def main() -> int:
    if sys.version_info < MIN_PYTHON:
        print(f"Aplikasi ini memerlukan Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} atau lebih baru.", file=sys.stderr)
        return 1
    try:
        import tkinter  # noqa: F401  (hanya memeriksa ketersediaan)
    except ImportError:
        print("Modul tkinter tidak tersedia pada instalasi Python ini; pasang Python dengan dukungan Tk.",
              file=sys.stderr)
        return 1
    enable_dpi_awareness()
    from gui.app import run

    return run()


if __name__ == "__main__":
    sys.exit(main())
