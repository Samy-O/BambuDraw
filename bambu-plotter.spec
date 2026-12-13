# PyInstaller build of Bambu Plotter, for Windows, macOS and Linux:
#     pyinstaller bambu-plotter.spec
# Output in dist/: "Bambu Plotter/" (a folder with the program), and on macOS "Bambu Plotter.app".
# A folder, not a single file: it starts faster and antivirus programs flag it less often.
import re
import sys
from pathlib import Path

ROOT = Path(SPECPATH)
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "plotter" / "__init__.py").read_text()).group(1)
NAME = "Bambu Plotter"
MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "ui"), "ui"), (str(ROOT / "assets" / "icon.png"), "assets")],
    excludes=["tkinter", "unittest", "pydoc", "test"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,                      # a window app: no terminal next to it
    icon=str(ROOT / "assets" / ("icon.ico" if WINDOWS else "icon.icns")),
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)

if MAC:
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(ROOT / "assets" / "icon.icns"),
        bundle_identifier="io.github.samy-o.bambu-plotter",
        version=VERSION,
        info_plist={
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            # macOS 15+ asks before an app talks to devices on the local network, and blocks it without this text.
            "NSLocalNetworkUsageDescription": "Bambu Plotter connects to your printer on the local network to send plots.",
            # the window loads the interface from a small server on 127.0.0.1
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
            "LSMinimumSystemVersion": "11.0",
        },
    )
