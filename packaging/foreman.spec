# PyInstaller: one folder holding foreman.exe (command line) and foreman-desktop.exe.
# Built by packaging\build-release.ps1.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

here = Path(SPECPATH)  # noqa: F821 - provided by PyInstaller

# Database migrations and built-in agent definitions are read as package data.
datas = collect_data_files("foreman") + copy_metadata("foreman") + copy_metadata("keyring")
hidden = collect_submodules("foreman") + ["keyring.backends.Windows"]


def analysis(script):
    return Analysis(  # noqa: F821
        [str(here / script)],
        pathex=[str(here.parent / "src")],
        datas=datas,
        hiddenimports=hidden,
        excludes=["tkinter", "pytest"],
    )


def program(found, name, console):
    return EXE(  # noqa: F821
        PYZ(found.pure),  # noqa: F821
        found.scripts,
        [],
        exclude_binaries=True,
        name=name,
        console=console,
        upx=False,  # compressed programs are more often taken for malware
    )


command_line = analysis("entry_cli.py")
window = analysis("entry_desktop.py")

COLLECT(  # noqa: F821
    program(command_line, "foreman", console=True),
    command_line.binaries,
    command_line.datas,
    program(window, "foreman-desktop", console=False),
    window.binaries,
    window.datas,
    name="standalone",
    upx=False,
)
