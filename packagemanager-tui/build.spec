# PyInstaller build of packagemanager-tui.exe; run `pyinstaller build.spec` in
# this folder. Analysis, PYZ and EXE are names PyInstaller puts in scope.
from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    ["packagemanager_tui.py"],
    # Textual loads its widgets lazily by name, which static analysis misses.
    hiddenimports=collect_submodules("textual.widgets"),
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name="packagemanager-tui",
    console=True,
    upx=False,
)
