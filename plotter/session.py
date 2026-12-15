"""The app's logic behind the window: files, settings, plan, printer. No GUI code.

Every public method is called from the page (ui/app.js) and returns plain JSON-able data.
Events for the page (log lines, printer status, upload progress) go through emit(dict).
"""
import json
import os
import re
import shutil
import sys
import threading
from pathlib import Path

from .gcode import (Settings, bounds_message, build_plan, fit_scale, home_gcode, placing_area, preview_gcode,
                    simplify, too_low, too_low_message)
from .printer import Printer
from .thumbnail import render as render_thumbnail
from .svgload import load_svg, strokes_of

def config_dir(name="BambuDraw"):
    """Where settings live: each system's usual place for them."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / name


CONFIG_DIR = config_dir()
OLD_CONFIG_DIR = config_dir("BambuPlotter")  # the app's name before it became BambuDraw


def bring_over_old_settings(new_file, old_file):
    """Copy the settings saved under the old name, once, if there are none under the new one yet."""
    if new_file.exists() or not old_file.is_file():
        return False
    try:
        new_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old_file, new_file)
        return True
    except OSError:
        return False
PREVIEW_STEP = 0.2  # mm: preview lines drop detail finer than this
MAX_TRAVELS = 20000
CONN_DEFAULTS = {"ip": "", "serial": "", "code": "", "method": "project_file", "name": "bambudraw",
                 "sd_prefix": "/sdcard/"}
BUSY_STATES = ("RUNNING", "PAUSE", "PREPARE", "SLICING")


def _flat(points):
    return [round(v, 2) for p in points for v in p]


class Session:
    def __init__(self, emit, dialogs=None, config_file=None):
        self.emit = emit
        self.dialogs = dialogs  # open_file() -> path | None, save_file(name) -> path | None
        if config_file:
            self.config_file = Path(config_file)
        else:
            self.config_file = CONFIG_DIR / "settings.json"
            bring_over_old_settings(self.config_file, OLD_CONFIG_DIR / "settings.json")
        cfg = self._read_config()
        self.s = Settings.from_dict(cfg.get("plot"))
        self.conn = {**CONN_DEFAULTS, **cfg.get("printer", {})}
        self.ui = cfg.get("ui", {})
        self.drawing = None
        self.raw_gcode = None
        self.file_name = None
        self.layers_on = {}
        self.include_fill = False
        self.plan = None
        self.printer = None
        self.sending = False
        self.sent = None  # {"lines", "seconds"} of the last file sent, for progress by line number
        self._lock = threading.Lock()
        self._save_timer = None

    # ---------- settings ----------
    def _read_config(self):
        try:
            return json.loads(self.config_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_config(self):
        try:
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            self.config_file.write_text(json.dumps({"plot": self.s.to_dict(), "printer": self.conn, "ui": self.ui},
                                                   indent=2), encoding="utf-8")
        except OSError as e:
            self.emit({"type": "log", "msg": f"Could not save settings: {e}"})

    def init(self, open_path=None):
        """First call from the page. open_path: a file given on the command line, loaded now."""
        opened = None
        if open_path and Path(open_path).is_file():
            p = Path(open_path)
            opened = self.load_text(p.name, p.read_text(encoding="utf-8", errors="replace"))
        return {"settings": self.s.to_dict(), "conn": self.conn, "ui": self.ui, "opened": opened,
                "defaults": Settings().to_dict(), "status": self._status()}

    def set_conn(self, conn):
        self.conn.update({k: str(v) for k, v in conn.items() if k in CONN_DEFAULTS})
        self.save_config()

    def set_ui(self, ui):
        self.ui.update(ui)
        self._save_soon()

    def _save_soon(self, delay=1.0):
        """Save once the changes stop for a moment, so a slider drag writes the file once."""
        if self._save_timer:
            self._save_timer.cancel()
        self._save_timer = threading.Timer(delay, self.save_config)
        self._save_timer.daemon = True
        self._save_timer.start()

    # ---------- files ----------
    def open_dialog(self):
        path = self.dialogs.open_file() if self.dialogs else None
        if not path:
            return None
        p = Path(path)
        return self.load_text(p.name, p.read_text(encoding="utf-8", errors="replace"))

    def load_text(self, name, text):
        """Load a drawing from its name and content (used by Open and by drag and drop)."""
        try:
            if name.lower().endswith(".svg") or text.lstrip()[:200].lstrip("﻿").startswith(("<?xml", "<svg")):
                drawing = load_svg(text.lstrip("﻿"))
                self.drawing, self.raw_gcode = drawing, None
            else:
                self.raw_gcode, self.drawing = text, None
        except Exception as e:  # a bad file must not break the app
            return {"error": f"Could not read {name}: {e}"}
        self.file_name = name
        fitted = False
        if self.drawing:
            names = [L.name.lower() for L in self.drawing.layers]
            self.layers_on = {L.key: n not in ("paper", "background") for L, n in zip(self.drawing.layers, names)}
            if self.drawing.layers and not any(self.layers_on.values()):
                self.layers_on = {L.key: True for L in self.drawing.layers}
            self.include_fill = self.drawing.fill_only > 0 and not any(
                strokes_of(L, False) for L in self.drawing.layers)
            w, h = (self.drawing.height, self.drawing.width) if self.s.rotate else (self.drawing.width,
                                                                                  self.drawing.height)
            k = self.s.scale / 100
            _, _, area_w, area_h = placing_area(self.s)
            if w * k > area_w or h * k > area_h:
                self.s.scale = fit_scale(self.drawing.width, self.drawing.height, self.s)
                self.s.center = True
                fitted = True
        return {"name": name, "kind": "svg" if self.drawing else "gcode", "fitted": fitted,
                "settings": self.s.to_dict(), "drawing": self._drawing_info()}

    def _drawing_info(self):
        d = self.drawing
        if not d:
            return None
        return {"page": [round(d.width, 2), round(d.height, 2)], "fill_only": d.fill_only,
                "include_fill": self.include_fill, "warnings": d.warnings,
                "layers": [{"key": L.key, "name": L.name, "color": L.color, "on": self.layers_on.get(L.key, True),
                            "count": len(strokes_of(L, True)),
                            "fill": sum(isinstance(s, tuple) for s in L.strokes)} for L in d.layers]}

    def save_gcode(self):
        text = self.current_gcode()
        if text is None:
            return {"error": "Nothing to save yet."}
        name = f"{self.conn.get('name') or 'plot'}.gcode"
        path = self.dialogs.save_file(name) if self.dialogs else None
        if not path:
            return None
        Path(path).write_text(text, encoding="utf-8")
        return {"saved": Path(path).name}

    def current_gcode(self):
        if self.raw_gcode is not None:
            return self.raw_gcode
        if self.plan and self.plan.strokes:
            return self.plan.gcode
        return None

    # ---------- plan ----------
    def update(self, settings, layers_on=None, include_fill=None):
        """Apply the form's settings and return the preview and the numbers to show."""
        with self._lock:
            self.s = Settings.from_dict({**self.s.to_dict(), **settings})
            if layers_on is not None:
                self.layers_on.update(layers_on)
            if include_fill is not None:
                self.include_fill = bool(include_fill)
            self._save_soon()
            return self._plan_result()

    def fit(self, settings):
        with self._lock:
            self.s = Settings.from_dict({**self.s.to_dict(), **settings})
            if self.drawing:
                self.s.scale = fit_scale(self.drawing.width, self.drawing.height, self.s)
                self.s.center = True
            self._save_soon()
            return {"settings": self.s.to_dict(), **self._plan_result()}

    def _plan_result(self):
        bed = [self.s.bed_w, self.s.bed_h]
        if self.raw_gcode is not None:
            self.plan = None
            strokes, travels = preview_gcode(self.raw_gcode, (self.s.z_up + self.s.z_down) / 2)
            low = self.raw_too_low = too_low(self.raw_gcode, self.s.min_z)
            return {"bed": bed, "page": None, "strokes": [_flat(simplify(s, PREVIEW_STEP)) for s in strokes],
                    "travels": [_flat(t) for t in travels[:MAX_TRAVELS]],
                    "notes": [too_low_message(low, self.s.min_z)] if low else [], "too_low": bool(low),
                    "stats": {"lines": self.raw_gcode.count("\n"), "strokes": len(strokes)}, "oob": False}
        if not self.drawing:
            self.plan = None
            return {"bed": bed, "page": None, "strokes": [], "travels": [], "notes": [], "stats": None, "oob": False,
                    "too_low": False}
        strokes = []
        for L in self.drawing.layers:
            if self.layers_on.get(L.key, True):
                strokes.extend(strokes_of(L, self.include_fill))
        p = self.plan = build_plan(strokes, self.drawing.width, self.drawing.height, self.s)
        return {
            "bed": bed, "page": [round(v, 2) for v in p.page], "oob": p.out_of_bounds, "too_low": bool(p.too_low),
            "strokes": [_flat(simplify(s, PREVIEW_STEP)) for s in p.strokes],
            "travels": [_flat(t) for t in p.travels[:MAX_TRAVELS]],
            "notes": p.notes + self.drawing.warnings,
            "stats": {"draw_m": p.draw_len / 1000, "travel_m": p.travel_len / 1000, "lifts": p.lifts,
                      "seconds": p.seconds, "lines": p.gcode.count("\n"),
                      "nozzle": [*p.nozzle_min, *p.nozzle_max] if p.strokes else None},
        }

    # ---------- printer ----------
    def _status(self):
        p = self.printer
        if not p:
            return {"conn": "off"}
        if p.error:
            return {"conn": "refused", "error": p.error}
        if not p.connected:
            return {"conn": "connecting", "ip": p.ip}
        st = p.state
        state, pct, rem = st.get("gcode_state", ""), st.get("mc_percent"), st.get("mc_remaining_time")
        # Fallback when the printer reports no percentage: the line it is on, out of the lines we sent.
        line = st.get("mc_print_line_number")
        if state in BUSY_STATES and not pct and self.sent and line:
            try:
                f = min(1.0, int(line) / self.sent["lines"])
                pct = int(100 * f)
                if not rem and self.sent["seconds"]:
                    rem = round(self.sent["seconds"] * (1 - f) / 60)
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        return {"conn": "connected", "ip": p.ip, "state": state, "pct": pct, "remaining": rem,
                "job": st.get("subtask_name") or st.get("gcode_file") or "", "error": st.get("print_error") or None,
                "sending": self.sending}

    def _push_status(self, *_):
        self.emit({"type": "status", **self._status()})

    def connect(self, conn=None):
        if conn:
            self.set_conn(conn)
        c = self.conn
        if not (c["ip"].strip() and c["serial"].strip() and c["code"].strip()):
            return {"error": "Fill in the IP address, serial number and access code first."}
        self.disconnect()
        self.printer = Printer(c["ip"], c["serial"], c["code"], on_status=self._push_status,
                               on_log=lambda m: self.emit({"type": "log", "msg": m}))
        self.printer.connect()
        return self._status()

    def disconnect(self):
        if self.printer:
            self.printer.disconnect()
            self.printer = None
        return self._status()

    def _need_printer(self):
        if not (self.printer and self.printer.connected):
            raise RuntimeError("Connect to the printer first.")
        return self.printer

    def _try(self, fn):
        try:
            fn()
            return {"ok": True}
        except Exception as e:
            return {"error": str(e)}

    def gcode_line(self, line):
        line = (line or "").strip()
        if not line:
            return {"ok": True}
        err = self._manual_z_error(line)
        if err:
            return {"error": err}
        return self._try(lambda: self._need_printer().gcode_line(line))

    def _manual_z_error(self, text):
        """The printer's Z is unknown here: refuse absolute Z below the minimum and any relative move down."""
        low = too_low(text, self.s.min_z)
        if low:
            return (f"Not sent: Z{low[0][1]:g} is below the {self.s.min_z:g} mm minimum nozzle height "
                    "and could scratch the bed.")
        relative = False
        for raw in text.splitlines():
            line = raw.split(";", 1)[0].strip().upper()
            word = line.split()[0] if line else ""
            relative = True if word == "G91" else False if word == "G90" else relative
            m = re.search(r"Z\s*(-\s*\d*\.?\d+)", line) if word in ("G0", "G1", "G00", "G01") else None
            if relative and m:
                return "Not sent: relative moves down in Z are refused, as the nozzle height is unknown. Use G90 and an absolute Z."
        return None

    def jog(self, what):
        s = self.s
        lines = {"home": home_gcode(s), "up": f"G0 Z{s.z_up:g} F{s.z_speed * 60:g}",
                 "down": f"G1 Z{s.z_down:g} F{s.z_speed * 60:g}"}
        if what == "outline":
            if not self.plan:
                return {"error": "Load an SVG first: the outline is the page's place on the bed."}
            x, y, w, h = self.plan.page
            off = bounds_message((x - s.pen_dx, y - s.pen_dy), (x + w - s.pen_dx, y + h - s.pen_dy), self.plan.page, s,
                                 what="page")
            if off:
                return {"error": "Not traced. " + off}
            f = s.travel_speed * 60 / 3
            pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
            cmd = "\n".join(["G90", lines["up"]] + [f"G0 X{px - s.pen_dx:.2f} Y{py - s.pen_dy:.2f} F{f:g}"
                                                    for px, py in pts])
        else:
            cmd = lines[what]
        return self.gcode_line(cmd)

    def job(self, cmd):
        if cmd not in ("pause", "resume", "stop"):
            return {"error": "Unknown command."}
        return self._try(lambda: getattr(self._need_printer(), cmd)())

    def check_send(self):
        """What the page should confirm before sending, or why it cannot send."""
        if self.sending:
            return {"error": "Already sending."}
        if self.current_gcode() is None:
            return {"error": "Nothing to plot yet. Open an SVG with visible strokes."}
        low = too_low(self.current_gcode(), self.s.min_z)  # checked on the exact text that would be sent
        if low:
            return {"error": too_low_message(low, self.s.min_z)}
        if self.raw_gcode is None and self.plan and self.plan.out_of_bounds:
            return {"error": self.plan.bounds_message}
        if not (self.printer and self.printer.connected):
            return {"error": "Connect to the printer first."}
        if self.printer.state.get("gcode_state") in BUSY_STATES:
            return {"error": "The printer is busy with another job."}
        est = self.plan.seconds if self.raw_gcode is None and self.plan else None
        return {"ok": True, "seconds": est}

    def send(self):
        chk = self.check_send()
        if "error" in chk:
            return chk
        text, p, c = self.current_gcode(), self.printer, dict(self.conn)
        plan = self.plan if self.raw_gcode is None else None
        self.sending = True
        self.sent = {"lines": text.count("\n") or 1, "seconds": plan.seconds if plan else None}
        self.save_config()

        def work():
            err = None
            try:
                thumb = None
                if c["method"] == "project_file":
                    try:
                        thumb = self._thumbnail(plan, text)
                    except Exception as e:  # a picture is not worth failing the plot for
                        self.emit({"type": "log", "msg": f"No thumbnail: {e}"})
                last = [0.0]

                def progress(sent, total):  # at most ~50 updates
                    f = sent / max(total, 1)
                    if f - last[0] >= 0.02 or sent == total:
                        last[0] = f
                        self.emit({"type": "upload", "f": f})

                p.send_and_start(text, name=c["name"].strip() or "bambudraw", method=c["method"],
                                 sd_prefix=c["sd_prefix"], progress=progress, thumbnail=thumb,
                                 seconds=plan.seconds if plan else None)
                self.emit({"type": "log", "msg": "Sent. The printer should start in a few seconds."})
            except Exception as e:
                err = f"Sending failed: {e}"
                self.emit({"type": "log", "msg": err})
            finally:
                self.sending = False
            self.emit({"type": "sent", "error": err})
            self._push_status()

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def _thumbnail(self, plan, text):
        if plan:
            return render_thumbnail(plan.strokes, plan.page)
        strokes, _ = preview_gcode(text, (self.s.z_up + self.s.z_down) / 2)  # a G-code file: frame its strokes
        pts = [p for st in strokes for p in st]
        if not pts:
            return None
        x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
        x1, y1 = max(p[0] for p in pts), max(p[1] for p in pts)
        return render_thumbnail(strokes, (x0, y0, max(x1 - x0, 1), max(y1 - y0, 1)))

    def close(self):
        if self._save_timer:
            self._save_timer.cancel()
        self.save_config()
        self.disconnect()
