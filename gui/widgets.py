"""Widget dan pembungkus dialog yang dipakai bersama oleh semua tab."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Sequence

MUTED = "#555555"   # kontras 7:1 di atas putih
ERROR = "#b00020"
PAD = 8


class Dialogs:
    """Seluruh dialog native dikumpulkan di sini agar dapat diganti (stub) saat pengujian."""

    def __init__(self, parent: tk.Misc) -> None:
        self._parent = parent

    def ask_open_file(self, title: str, filetypes: Sequence[tuple[str, str]] = (("Semua berkas", "*.*"),),
                      initialdir: str | None = None) -> str:
        return filedialog.askopenfilename(parent=self._parent, title=title, filetypes=list(filetypes),
                                          initialdir=initialdir or None) or ""

    def ask_directory(self, title: str, initialdir: str | None = None) -> str:
        return filedialog.askdirectory(parent=self._parent, title=title, initialdir=initialdir or None,
                                       mustexist=True) or ""

    def ask_save_file(self, title: str, initialfile: str = "", initialdir: str | None = None) -> str:
        # confirmoverwrite=False: penimpaan diatur oleh opsi "Timpa jika sudah ada" di aplikasi
        return filedialog.asksaveasfilename(parent=self._parent, title=title, initialfile=initialfile,
                                            initialdir=initialdir or None, confirmoverwrite=False) or ""

    def show_error(self, title: str, message: str) -> None:
        messagebox.showerror(title, message, parent=self._parent)

    def show_info(self, title: str, message: str) -> None:
        messagebox.showinfo(title, message, parent=self._parent)

    def ask_yes_no(self, title: str, message: str) -> bool:
        return bool(messagebox.askyesno(title, message, parent=self._parent, icon="warning"))


class ResultPanel(ttk.LabelFrame):
    """Panel baris ``label : nilai``; nilai berupa Entry read-only sehingga dapat diseleksi dan disalin."""

    def __init__(self, master: tk.Misc, title: str, placeholder: str = "Belum ada hasil.") -> None:
        super().__init__(master, text=title, padding=PAD)
        self.columnconfigure(1, weight=1)
        self._placeholder_text = placeholder
        self._widgets: list[tk.Widget] = []
        self._vars: list[tuple[str, tk.StringVar]] = []
        self.clear()

    def clear(self, message: str | None = None, *, error: bool = False) -> None:
        self._reset()
        label = ttk.Label(self, text=message if message is not None else self._placeholder_text,
                          foreground=ERROR if error else MUTED, wraplength=640, justify="left")
        label.grid(row=0, column=0, columnspan=2, sticky="w")
        self._widgets.append(label)

    def set_rows(self, rows: Sequence[tuple[str, str]]) -> None:
        self._reset()
        for index, (name, value) in enumerate(rows):
            caption = ttk.Label(self, text=f"{name}:")
            caption.grid(row=index, column=0, sticky="nw", padx=(0, PAD), pady=2)
            var = tk.StringVar(value=value)
            entry = ttk.Entry(self, textvariable=var, state="readonly")
            entry.grid(row=index, column=1, sticky="ew", pady=2)
            self._widgets += [caption, entry]
            self._vars.append((name, var))

    def rows(self) -> list[tuple[str, str]]:
        """Isi panel saat ini (dipakai pengujian)."""
        return [(name, var.get()) for name, var in self._vars]

    def _reset(self) -> None:
        for widget in self._widgets:
            widget.destroy()
        self._widgets.clear()
        self._vars.clear()


def path_row(parent: tk.Misc, row: int, label: str, variable: tk.StringVar) -> ttk.Entry:
    """Satu baris ``label  [entry]`` pada grid ``parent``; tombol ditambahkan pemanggil pada kolom 2 dst."""
    ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, PAD), pady=4)
    entry = ttk.Entry(parent, textvariable=variable)
    entry.grid(row=row, column=1, sticky="ew", pady=4)
    return entry
