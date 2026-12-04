# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone StealthApp."""

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [("config.example.json", ".")]
binaries = []
hiddenimports = [
    *collect_submodules("stealthapp"),
    "pyaudiowpatch",
    "sounddevice",
    "pytesseract",
    "markdown",
    "pygments",
    "pygments.styles.monokai",
    "httpx",
    "PIL",
    "numpy",
]

for pkg in ("faster_whisper", "ctranslate2"):
    pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_bins
    hiddenimports += pkg_hidden

a = Analysis(
    ["src/stealthapp/app.py"],
    pathex=["src"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

# PyQt6 bundles an older MSVCP140.dll (14.26) in PyQt6/Qt6/bin which conflicts
# with ctranslate2's VS2022 std::mutex ABI (0xC0000005). Drop PyQt6's stale copies
# so all binaries resolve against the newer top-level runtime DLLs.
_STALE_QT_RUNTIME = {
    "msvcp140.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
}
a.binaries = [
    entry
    for entry in a.binaries
    if not (
        "pyqt6" in entry[0].replace("\\", "/").lower()
        and entry[0].replace("\\", "/").lower().rsplit("/", 1)[-1] in _STALE_QT_RUNTIME
    )
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="StealthApp",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="StealthApp",
)
