"""Memindai seluruh file .py proyek (via ast) agar tidak ada import library kompresi terlarang."""
from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "env", "node_modules", ".vscode"}

FORBIDDEN = frozenset(
    {
        # stdlib terkait kompresi/arsip
        "zlib", "gzip", "bz2", "lzma", "zipfile", "tarfile",
        "_lzma", "_bz2", "zipimport", "compression",
        # pihak ketiga umum
        "zstandard", "brotli", "lz4", "snappy", "py7zr", "rarfile", "lzo", "zopfli",
    }
)
FORBIDDEN_CALLS = frozenset({"make_archive", "unpack_archive"})


def _is_forbidden(module: str) -> bool:
    return module.split(".")[0] in FORBIDDEN


def find_violations(source: str, filename: str = "<string>") -> list[str]:
    """Kembalikan daftar pelanggaran (teks) pada source Python."""
    tree = ast.parse(source, filename=filename)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden(alias.name):
                    found.append(f"{filename}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module and _is_forbidden(node.module):
                found.append(f"{filename}:{node.lineno}: from {node.module} import ...")
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else (
                func.attr if isinstance(func, ast.Attribute) else None
            )
            if name in FORBIDDEN_CALLS:
                found.append(f"{filename}:{node.lineno}: panggilan {name}()")
            if name in {"__import__", "import_module"} and node.args:
                arg = node.args[0]
                if (
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and _is_forbidden(arg.value)
                ):
                    found.append(f"{filename}:{node.lineno}: {name}({arg.value!r})")
    return found


def iter_project_files(root: Path):
    for path in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        yield path


class ForbiddenImportsTest(unittest.TestCase):
    def test_project_has_no_forbidden_imports(self):
        violations: list[str] = []
        scanned = 0
        for path in iter_project_files(ROOT):
            scanned += 1
            source = path.read_text(encoding="utf-8")
            violations += find_violations(source, str(path.relative_to(ROOT)))
        self.assertGreater(scanned, 0, "tidak ada file .py yang dipindai")
        self.assertEqual(violations, [], "Import terlarang ditemukan:\n" + "\n".join(violations))

    def test_scan_includes_this_test_file(self):
        names = {p.name for p in iter_project_files(ROOT)}
        self.assertIn(Path(__file__).name, names)


class DetectorSelfTest(unittest.TestCase):


    def test_detects_various_forms(self):
        cases = [
            "import zlib",
            "import os, gzip",
            "import bz2.foo",
            "from lzma import LZMACompressor",
            "from zipfile import ZipFile",
            "import tarfile as t",
            "__import__('zlib')",
            "import importlib\nimportlib.import_module('lzma')",
            "import shutil\nshutil.make_archive('a', 'zip', '.')",
            "import zstandard",
        ]
        for src in cases:
            with self.subTest(src=src):
                self.assertTrue(find_violations(src), f"tidak terdeteksi: {src!r}")

    def test_allows_safe_code(self):
        safe = "import hashlib, struct, heapq\nfrom pathlib import Path\nx = 'zlib'\n"
        self.assertEqual(find_violations(safe), [])

    def test_violating_file_on_disk_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.py"
            bad.write_text("import zlib\n", encoding="utf-8")
            found = [v for p in iter_project_files(Path(tmp))
                     for v in find_violations(p.read_text(encoding="utf-8"), p.name)]
            self.assertEqual(len(found), 1)


if __name__ == "__main__":
    unittest.main()
