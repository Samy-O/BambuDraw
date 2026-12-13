# BambuDraw Plotter for Bambu A1

A small desktop app that plots SVGs with a pen on a Bambu Lab A1, over the local network. It sends only your own G-code: no purge line, no bed levelling, no heating. It looks like its sibling, [Attractor Plotter](https://github.com/Samy-O/attractor-plotter-gazer), and reads its SVG exports as they are.

Open or drop an SVG, choose its layers and its place on the bed, check the preview, and press **Send & plot**. The app uploads the G-code to the printer's SD card, starts it, and shows its progress with Pause, Resume and Stop. You can also open an existing `.gcode` file and send it unchanged.

## Printer setup

1. On the printer, open **Settings → Network**. Turn on **LAN Only Mode**, then **Developer Mode**. Since the 2025 firmware, the printer refuses commands from other apps without Developer Mode. While it is on, Bambu Handy and cloud printing do not work.
2. Note the **IP address** and the **access code** from the same screen, and the **serial number** from **Settings → Device**.
3. Leave an SD card in the printer: the app uploads to it.

## Run it

You need Python 3.11 to 3.15 on Windows (`winget install Python.Python.3.13`). Then double-click `run.bat`. The first run installs the dependencies (`paho-mqtt`, `svgelements`, `pywebview`) into `%LOCALAPPDATA%\BambuPlotter\venv`; later runs start at once.

The window uses Edge WebView2, which is part of Windows 11. You can drag an SVG onto `run.bat` to open it directly.

If the window ever fails to open, `python app.py --browser` runs the same app in your browser at `http://127.0.0.1:8765`.

## First plot

1. **Printer:** enter the IP address, serial number and access code, then press **Connect**. The dot at the top right fills in once the printer answers.
2. **Pen:** set **Down Z** and **Up Z** to match your pen holder, and the **offset** if the pen tip is not under the nozzle. Copy these values from the G-code you plot with today.
3. **G-code:** check the header. The default homes with `G28`. If your current G-code starts differently, for example to keep homing from touching the pen, paste its start there.
4. **Drawing:** pick the layers. A layer named "paper" or "background" starts off. A page larger than the bed, such as A4 landscape, is scaled to fit when it opens. The preview shows the bed from above, front at the bottom, with the page dashed.
5. **Manual control → Trace page** moves the raised pen around the page's corners so you can line up the paper.
6. Press **Send & plot**.

The app sends the G-code inside a `.gcode.3mf`, the way the slicer does, with a picture of the drawing and the time estimate for the printer's screen. The G-code carries the progress markers the printer reads (`M73`), so its screen and the app show the percentage and the time left. The A1 refuses the other start method, `gcode_file` (plain `.gcode`): it stays in **Printer → Advanced** for other models.

## SVG support

The app reads paths, rectangles, circles, ellipses, lines, polylines and polygons, with transforms and units, and flattens curves into 0.25 mm segments. Inkscape layers become checkboxes. Text, images and `<use>` clones are ignored: convert them to paths first.

Only stroked shapes are drawn. If a layer that is on has filled shapes with no stroke, the app offers to draw their outlines.

## Settings

Settings, including the access code, are stored in `%APPDATA%\BambuPlotter\settings.json`.

## Code layout

| File | Description |
|---|---|
| `app.py` | opens the window (pywebview), or serves the page with `--browser` |
| `ui/index.html`, `ui/app.css`, `ui/app.js` | the interface |
| `plotter/session.py` | what the interface calls: files, settings, plan, printer |
| `plotter/svgload.py` | SVG to polylines in millimetres, by layer |
| `plotter/gcode.py` | placement, stroke order, G-code, time estimate |
| `plotter/printer.py` | FTPS upload (port 990) and MQTT control (port 8883) |

Nothing under `plotter/` uses the window. The tests run with `python -m unittest tests.test_core tests.test_session`.
