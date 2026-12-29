# PyInstaller build of BambuDraw, for Windows, macOS and Linux:
#     pyinstaller bambudraw.spec
# Output in dist/: "BambuDraw/" (a folder with the program), and on macOS "BambuDraw.app".
# A folder, not a single file: it starts faster and antivirus programs flag it less often.
import re
import sys
from pathlib import Path

ROOT = Path(SPECPATH)
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "plotter" / "__init__.py").read_text()).group(1)
NAME = "BambuDraw"
MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
LINUX = sys.platform.startswith("linux")

# Libraries Qt's window and web engine load on Linux that a desktop may not have: without them the app exits before
# its window opens. Bundled, so it starts without installing anything. Install them on the build machine first
# (see .github/workflows/build.yml); the build stops if one is missing.
LINUX_LIBS = ["libwayland-server.so.0", "libxkbcommon-x11.so.0", "libxcb-cursor.so.0", "libxcb-icccm.so.4",
              "libxcb-image.so.0", "libxcb-keysyms.so.1", "libxcb-render-util.so.0", "libxcb-shape.so.0",
              "libxcb-util.so.1", "libxcb-xkb.so.1"]


def system_libs(names):
    import subprocess
    found = {}
    for line in subprocess.run(["ldconfig", "-p"], capture_output=True, text=True).stdout.splitlines():
        name, _, path = line.strip().partition(" => ")
        name = name.split(" ")[0]
        if name in names and "x86-64" in line and name not in found:
            found[name] = path
    missing = [n for n in names if n not in found]
    if missing:
        raise SystemExit(f"Install these libraries before building: {', '.join(missing)}")
    return [(path, ".") for path in found.values()]


# Qt files PyInstaller collects that the window does not use: it shows one web page in a QWebEngineView, with no QML
# imports, no GTK theme and no developer tools. English is the web engine's fallback language, so it stays.
QT = "PyQt6/Qt6/"
UNUSED_QT = (QT + "qml/", QT + "translations/", QT + "plugins/platformthemes/libqgtk3.so",
             QT + "resources/qtwebengine_devtools_resources")
KEEP_QT = (QT + "translations/qtwebengine_locales/en-US.pak",)


def trim_qt(binaries, datas):
    """Drop UNUSED_QT, and the libraries that only those files load. A library nothing links to stays, as it may be
    loaded by name while the app runs."""
    from PyInstaller.depend.bindepend import get_imports

    def unused(entry):
        return entry[0].startswith(UNUSED_QT) and not entry[0].startswith(KEEP_QT)

    libs = {Path(dest).name: src for dest, src, kind in binaries if kind == "BINARY"}

    def reached(entries):
        names, todo = set(), [src for _, src, kind in entries if kind in ("BINARY", "EXTENSION")]
        while todo:
            for name, _ in get_imports(todo.pop()):
                name = Path(name).name
                if name in libs and name not in names:
                    names.add(name)
                    todo.append(libs[name])
        return names

    # What the kept files need. Libraries do not count as users by themselves, or each would keep its own family.
    dropped = [e for e in binaries if unused(e)]
    kept = [e for e in binaries if not unused(e)]
    only_unused = reached(dropped)
    users = [e for e in kept if Path(e[0]).name not in only_unused]
    only_unused -= reached(users) | set(LINUX_LIBS)
    return ([e for e in kept if Path(e[0]).name not in only_unused],
            [e for e in datas if not unused(e) and Path(e[0]).name not in only_unused])


# The packages the app bundles, on one system or another: their licences go in "licenses/", with the app's own.
BUNDLED = ["paho-mqtt", "svgelements", "pywebview", "bottle", "proxy_tools", "typing_extensions", "pyinstaller",
           "QtPy", "packaging", "PyQt6", "PyQt6-Qt6", "PyQt6-sip", "PyQt6-WebEngine", "PyQt6-WebEngine-Qt6",
           "pythonnet", "clr_loader", "cffi", "pycparser", "pyobjc-core", "pyobjc-framework-Cocoa",
           "pyobjc-framework-Quartz", "pyobjc-framework-WebKit", "pyobjc-framework-Security",
           "pyobjc-framework-UniformTypeIdentifiers"]


def licenses():
    import sysconfig
    from importlib import metadata
    out = [(str(ROOT / "LICENSE"), "licenses/BambuDraw")]
    for folder in (sysconfig.get_path("stdlib"), sys.base_prefix):
        if (Path(folder) / "LICENSE.txt").is_file():
            out.append((str(Path(folder) / "LICENSE.txt"), "licenses/Python"))
            break
    for name in BUNDLED:
        try:
            files = metadata.files(name) or []
        except metadata.PackageNotFoundError:
            continue  # not used on this system
        for f in files:
            if ".dist-info" in f.parts[0] and re.match(r"(licen[sc]e|copying|notice)", f.name, re.I):
                out.append((str(f.locate()), f"licenses/{name}"))
    return out


a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    binaries=system_libs(LINUX_LIBS) if LINUX else [],
    datas=[(str(ROOT / "ui"), "ui"), (str(ROOT / "assets" / "icon.png"), "assets"), *licenses()],
    excludes=["tkinter", "unittest", "pydoc", "test"],
    noarchive=False,
)
if LINUX:
    a.binaries, a.datas = trim_qt(a.binaries, a.datas)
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

# The app's licence also goes next to the program, where people look for it
import shutil
shutil.copy(ROOT / "LICENSE", Path(DISTPATH) / NAME / "LICENSE.txt")

if WINDOWS:
    # .NET reads <exe>.config from next to the program: see the comment in the file
    shutil.copy(ROOT / "assets" / f"{NAME}.exe.config", Path(DISTPATH) / NAME / f"{NAME}.exe.config")

if MAC:
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(ROOT / "assets" / "icon.icns"),
        bundle_identifier="io.github.samy-o.bambudraw",
        version=VERSION,
        info_plist={
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            # macOS 15+ asks before an app talks to devices on the local network, and blocks it without this text.
            "NSLocalNetworkUsageDescription": "BambuDraw connects to your printer on the local network to send plots.",
            # the window loads the interface from a small server on 127.0.0.1
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
            "LSMinimumSystemVersion": "11.0",
        },
    )
