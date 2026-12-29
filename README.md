# BambuDraw Plotter for Bambu A1

A small desktop app that plots SVGs with a pen on a Bambu Lab A1, over the local network. It sends only your own G-code: no purge line, no bed levelling, no heating. It looks like its sibling, [Attractor Plotter](https://github.com/Samy-O/attractor-plotter-gazer), and reads its SVG exports as they are.

Open or drop an SVG, choose its layers and its place on the bed, check the preview, and press **Send & plot**. The app uploads the G-code to the printer's SD card, starts it, and shows its progress with Pause, Resume and Stop. You can also open an existing `.gcode` file and send it unchanged.

BambuDraw is an independent project, not made or endorsed by Bambu Lab.

## Install

Download the file for your system from the [latest release](../../releases/latest).

**Windows 10 or 11:** unzip `BambuDraw-…-windows-x64.zip` and run `BambuDraw.exe` in the `BambuDraw` folder. The app is not signed, so Windows SmartScreen warns on the first start: choose **More info**, then **Run anyway**. The window uses Edge WebView2, which comes with Windows.

**macOS 11 or later, Apple silicon:** open `BambuDraw-…-macos-arm64.dmg` and drag the app to Applications. The app is not signed, so macOS refuses to open it at first. Open it once, then go to **System Settings → Privacy & Security** and choose **Open Anyway**. If macOS says the app is damaged, run this in Terminal, then open it again:

```sh
xattr -dr com.apple.quarantine "/Applications/BambuDraw.app"
```

On the first connection, allow the app to find devices on your local network, or it cannot reach the printer. Intel Macs: run it from source.

**Linux, x64:** extract `BambuDraw-…-linux-x64.tar.gz` and run `BambuDraw/BambuDraw`. The window uses Qt, which is included with the libraries it needs, so there is nothing to install. It draws in software, so it needs no GPU and also runs in WSL on Windows 11 and in virtual machines (`BAMBUDRAW_GPU=1` uses the GPU instead). If it does not start, run it from a terminal to see why.

## Printer setup

1. On the printer, open **Settings → Network**. Turn on **LAN Only Mode**, then **Developer Mode**. Since the 2025 firmware, the printer refuses commands from other apps without Developer Mode. While it is on, Bambu Handy and cloud printing do not work.
2. Note the **IP address** and the **access code** from the same screen, and the **serial number** from **Settings → Device**.
3. Leave an SD card in the printer: the app uploads to it.

## First plot

1. **Printer:** enter the IP address, serial number and access code, then press **Connect**. The dot at the top right fills in once the printer answers.
2. **Pen:** set **Down Z** (the nozzle height while the pen touches the paper), **Up Z**, and the **offset** of the pen tip from the nozzle: Y is negative when the pen is in front of the nozzle. The nozzle is never sent below **Min Z**, so it cannot scratch the bed: plots, files and manual commands that would go lower are refused.
3. **G-code:** check the header. The default homes X and Y, moves the nozzle over the bed, then homes Z there, since the A1 probes Z with the nozzle. The pen must sit above the nozzle tip while it probes. If probing upsets your pen holder, turn off **Home Z before plotting**: the plot then lifts the pen 5 mm and homes X and Y only. Home Z yourself first (Home in Manual control, or on the printer), then set up the pen height.
4. **Drawing:** pick the layers. A layer named "paper" or "background" starts off. A page larger than the bed, such as A4 landscape, is scaled to fit when it opens. The preview shows the bed from above, front at the bottom, with the page dashed. With a pen offset, the pen cannot reach a strip at the edge of the bed, as the nozzle has to stay over it: the strip is hatched, and **Allow for the pen offset** in Placement makes Centre and Fit avoid it.
5. **Manual control → Trace page** moves the raised pen around the page's corners so you can line up the paper. It refuses when a corner would take the nozzle past the edge of the bed.
6. Press **Send & plot**.

The app sends the G-code inside a `.gcode.3mf`, the way the slicer does, with a picture of the drawing and the time estimate for the printer's screen. The G-code carries the progress markers the printer reads (`M73`), so its screen and the app show the percentage and the time left. The A1 refuses the other start method, `gcode_file` (plain `.gcode`): it stays in **Printer → Advanced** for other models.

## SVG support

The app reads paths, rectangles, circles, ellipses, lines, polylines and polygons, with transforms and units, and flattens curves into 0.25 mm segments. Inkscape layers become checkboxes. Text, images and `<use>` clones are ignored: convert them to paths first.

Only stroked shapes are drawn. If a layer that is on has filled shapes with no stroke, the app offers to draw their outlines.

## Settings

Settings, including the access code in plain text, are saved a second after each change:

| System | File |
|---|---|
| Windows | `%APPDATA%\BambuDraw\settings.json` |
| macOS | `~/Library/Application Support/BambuDraw/settings.json` |
| Linux | `~/.config/BambuDraw/settings.json` |

Settings saved by an earlier version, when the app was called Bambu Plotter, are copied over on the first start.

## Run from source

With Python 3.11 to 3.15:

```sh
python -m pip install -r requirements.txt
python app.py              # the window
python app.py --browser    # the same app in your browser, at http://127.0.0.1:8765
```

On Windows, `run.bat` does this in a virtual environment of its own. You can drag an SVG onto it to open the SVG directly.

## Development

The tests need only `paho-mqtt` and `svgelements`:

```sh
python -m unittest tests.test_core tests.test_session
```

Build the app for the system you are on with PyInstaller. The result is in `dist/`:

```sh
python -m pip install -r requirements-build.txt
python -m PyInstaller bambudraw.spec
```

`python tools/make_icon.py` redraws the icons in `assets/`.

### Releasing

GitHub Actions builds Windows, macOS and Linux packages when a version tag is pushed (`.github/workflows/release.yml`):

1. Set `__version__` in `plotter/__init__.py`, for example `0.2.0`, and merge it to `main`.
2. Tag that commit and push the tag: `git tag v0.2.0 && git push origin v0.2.0`.
3. The workflow builds and tests the three packages (`.github/workflows/build.yml`). As soon as the Windows and Linux packages are ready it creates a draft release with them: check it on GitHub and publish it. GitHub's Mac machines can be queued for a long time, so the macOS package is added to the release when its build finishes, also after the release is published.

Pull requests that change the app or its build also build the three packages, without releasing, and so does **Run workflow** in the Actions tab. The packages appear as downloads on the run.

## Code layout

| File | Description |
|---|---|
| `app.py` | opens the window (pywebview), or serves the page with `--browser` |
| `ui/index.html`, `ui/app.css`, `ui/app.js` | the interface |
| `ui/fonts/` | JetBrains Mono, bundled so the app works offline (SIL Open Font License, in `OFL.txt`) |
| `plotter/session.py` | what the interface calls: files, settings, plan, printer |
| `plotter/svgload.py` | SVG to polylines in millimetres, by layer |
| `plotter/gcode.py` | placement, stroke order, homing, G-code, progress markers, time estimate |
| `plotter/printer.py` | FTPS upload (port 990) and MQTT control (port 8883) |
| `plotter/thumbnail.py` | the picture of the plot shown on the printer's screen |
| `bambudraw.spec` | the PyInstaller build |
| `tools/make_icon.py`, `assets/` | the app icon |

Nothing under `plotter/` uses the window.

## License

[MIT](LICENSE). The bundled JetBrains Mono font is under the [SIL Open Font License](ui/fonts/OFL.txt). The packages also carry the licences of the libraries they bundle, in `_internal/licenses` (on macOS, inside the app). The Linux package bundles PyQt6, which is under the GPL v3, so that package as a whole is distributed under the GPL v3.
