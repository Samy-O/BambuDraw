"""Turn page strokes into a plot: placement on the bed, stroke order, G-code and estimates. Pure."""
import math
import re
from dataclasses import asdict, dataclass, field

# The A1 probes Z with the nozzle, and homing X leaves the nozzle off the bed: a plain G28 would probe
# over nothing. So: home X and Y, lift a little (relative moves work before Z is homed), move over the
# bed, and only then home Z. Bambu's own A1 start G-code does the same.
HOME_SEQUENCE = """G28 X Y ; home X and Y: the nozzle ends up off the bed
G91
G1 Z5 F{z_feed} ; lift a little before moving
G90
G0 X{probe_x} Y{probe_y} F{travel_feed} ; over the bed
G28 Z ; home Z here, with the nozzle as the probe"""

# With Home Z off: Z was homed and the pen height set up by hand, and probing again would upset the pen
# holder. Lift the pen clear (a relative move, safe at any height), then home X and Y only.
HOME_XY_SEQUENCE = """G91
G1 Z5 F{z_feed} ; lift the pen clear before homing X and Y
G90
G28 X Y ; home X and Y only: Z stays as you set it up"""

# {home} is replaced by one of the sequences above, as the Home Z setting says.
DEFAULT_HEADER = """; BambuDraw
G21 ; millimetres
G90 ; absolute coordinates
{home}
G0 Z{z_up} F{z_feed} ; pen up
"""

# Park in the middle of X: at the end of X the head sits by the A1's filament cutter, and the next plot's homing
# then knocks it. Y at the far end brings the bed forward, so the paper is easy to take.
DEFAULT_FOOTER = """G0 Z{z_park} F{z_feed} ; lift the pen clear
G0 X{mid_x} Y{bed_h} F{travel_feed} ; middle of X, away from the filament cutter; bed forward
M400 ; wait for the moves to finish
"""

# Earlier defaults. Settings save the header and footer, so a saved copy of one of these is replaced by the
# current default when loaded; one the user edited is kept.
OLD_HEADERS = [
    # first version: plain G28 homes Z with the nozzle off the bed
    "; Bambu Plotter\nG21 ; millimetres\nG90 ; absolute coordinates\n"
    "G28 ; home all axes. Replace this if homing would hit the pen\nG0 Z{z_up} F{z_feed} ; pen up\n",
    "; Bambu Plotter\nG21 ; millimetres\nG90 ; absolute coordinates\n" + HOME_SEQUENCE
    + "\nG0 Z{z_up} F{z_feed} ; pen up\n",
    # homing written out, before the Home Z setting
    "; BambuDraw\nG21 ; millimetres\nG90 ; absolute coordinates\n" + HOME_SEQUENCE
    + "\nG0 Z{z_up} F{z_feed} ; pen up\n",
]
OLD_FOOTERS = [
    # parked at the end of X, by the filament cutter
    "G0 Z{z_park} F{z_feed} ; lift the pen clear\nG0 X{bed_w} Y{bed_h} F{travel_feed} ; move out of the way\n"
    "M400 ; wait for the moves to finish\n",
]


@dataclass
class Settings:
    bed_w: float = 256.0
    bed_h: float = 256.0
    scale: float = 100.0         # percent
    rotate: bool = False         # turn the page 90 degrees clockwise
    center: bool = True          # centre the page on the bed
    origin_x: float = 0.0        # else: bed position of the page's bottom-left corner
    origin_y: float = 0.0
    allow_offset: bool = False   # centre and fit in the part of the bed the pen can reach, see reach()
    fit_margin: float = 5.0      # margin kept by "Fit to bed"
    z_down: float = 2.0          # nozzle height while the pen touches the paper
    z_up: float = 5.0
    min_z: float = 1.0           # the nozzle is never sent lower than this, so it cannot scratch the bed
    draw_speed: float = 40.0     # mm/s
    travel_speed: float = 150.0  # mm/s
    z_speed: float = 10.0        # mm/s
    pen_dx: float = 0.0          # pen tip position relative to the nozzle
    pen_dy: float = 0.0
    probe_x: float = 128.0       # where the nozzle probes Z when homing: over the bed
    probe_y: float = 128.0
    home_z: bool = True          # off: Z is homed by hand before plotting, and the plot homes X and Y only
    optimize: bool = True
    min_seg: float = 0.05        # drop points closer than this to the previous one
    header: str = DEFAULT_HEADER
    footer: str = DEFAULT_FOOTER

    @classmethod
    def from_dict(cls, d):
        known = {k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__}
        if known.get("header") in OLD_HEADERS:
            known["header"] = DEFAULT_HEADER
        if known.get("footer") in OLD_FOOTERS:
            known["footer"] = DEFAULT_FOOTER
        return cls(**known)

    def to_dict(self):
        return asdict(self)


@dataclass
class Plan:
    strokes: list               # pen positions on the bed, in drawing order
    travels: list               # pen-up moves, ((x0, y0), (x1, y1))
    page: tuple                 # page rectangle on the bed: (x, y, w, h)
    gcode: str
    draw_len: float = 0.0
    travel_len: float = 0.0
    lifts: int = 0
    seconds: float = 0.0
    out_of_bounds: bool = False
    nozzle_min: tuple = (0.0, 0.0)
    nozzle_max: tuple = (0.0, 0.0)
    notes: list = field(default_factory=list)
    too_low: list = field(default_factory=list)  # (line number, z) of moves below min_z
    bounds_message: str = ""  # what is out of bounds, by how much, and what to do


def placed_page_size(page_w, page_h, s):
    w, h = (page_h, page_w) if s.rotate else (page_w, page_h)
    k = s.scale / 100.0
    return w * k, h * k


BOUNDS_TOL = 0.01  # mm past the edge of the bed that still counts as on it: positions are rounded to this


def reach(s):
    """Where the pen can draw: (x, y, w, h) of the bed positions the pen gets to with the nozzle over the bed.
    A pen 20 mm in front of the nozzle cannot reach the back 20 mm."""
    x, y = max(0.0, s.pen_dx), max(0.0, s.pen_dy)
    return x, y, s.bed_w + min(0.0, s.pen_dx) - x, s.bed_h + min(0.0, s.pen_dy) - y


def placing_area(s):
    """The area used by "Centre on bed" and "Fit to bed"."""
    return reach(s) if s.allow_offset else (0.0, 0.0, s.bed_w, s.bed_h)


def fit_scale(page_w, page_h, s):
    """Largest scale, in percent, that fits the page in the placing area inside the fit margin."""
    w, h = placed_page_size(page_w, page_h, Settings(rotate=s.rotate, scale=100.0))
    if w <= 0 or h <= 0:
        return 100.0
    _, _, area_w, area_h = placing_area(s)
    avail_w, avail_h = area_w - 2 * s.fit_margin, area_h - 2 * s.fit_margin
    return max(1.0, math.floor(min(avail_w / w, avail_h / h) * 1000) / 10)


def place(strokes, page_w, page_h, s):
    """Page coordinates (mm, y down) -> pen coordinates on the bed (mm, y up, origin front-left)."""
    k = s.scale / 100.0
    w, h = placed_page_size(page_w, page_h, s)
    if s.center:
        ax, ay, aw, ah = placing_area(s)
        ox, oy = ax + (aw - w) / 2, ay + (ah - h) / 2
    else:
        ox, oy = s.origin_x, s.origin_y
    out = []
    for st in strokes:
        if s.rotate:  # clockwise as seen on the page: (x, y) -> (page_h - y, x)
            pts = [((page_h - y) * k + ox, h - x * k + oy) for x, y in st]
        else:
            pts = [(x * k + ox, h - y * k + oy) for x, y in st]
        out.append(pts)
    return out, (ox, oy, w, h)


def simplify(stroke, min_seg):
    if len(stroke) < 2:
        return stroke
    out = [stroke[0]]
    for p in stroke[1:-1]:
        if math.dist(p, out[-1]) >= min_seg:
            out.append(p)
    if math.dist(stroke[-1], out[-1]) > 1e-9 or len(out) == 1:
        out.append(stroke[-1])
    return out


def order_strokes(strokes, start=(0.0, 0.0)):
    """Greedy nearest neighbour on stroke ends, reversing a stroke when its far end is closer."""
    n = len(strokes)
    if n < 2:
        return list(strokes)
    xs = [p[0] for s in strokes for p in (s[0], s[-1])]
    ys = [p[1] for s in strokes for p in (s[0], s[-1])]
    extent = max(max(xs) - min(xs), max(ys) - min(ys), 1e-6)
    cell = max(extent / math.sqrt(n), 1e-3)
    grid = {}
    for i, s in enumerate(strokes):
        for rev, p in ((False, s[0]), (True, s[-1])):
            grid.setdefault((int(p[0] // cell), int(p[1] // cell)), []).append((p, i, rev))
    used = [False] * n
    out, cur = [], start
    max_ring = int(extent / cell) + 2
    for _ in range(n):
        cx, cy = int(cur[0] // cell), int(cur[1] // cell)
        best = None
        r = 0
        while r <= max_ring + abs(cx) + abs(cy):
            for gx in range(cx - r, cx + r + 1):
                for gy in (range(cy - r, cy + r + 1) if gx in (cx - r, cx + r) else (cy - r, cy + r)):
                    bucket = grid.get((gx, gy))
                    if not bucket:
                        continue
                    keep = []
                    for e in bucket:
                        if used[e[1]]:
                            continue
                        keep.append(e)
                        d = math.dist(cur, e[0])
                        if best is None or d < best[0]:
                            best = (d, e[1], e[2])
                    grid[(gx, gy)] = keep
            # everything in ring r+1 or further is at least r*cell away
            if best is not None and best[0] <= r * cell:
                break
            r += 1
        if best is None:
            break
        _, i, rev = best
        used[i] = True
        s = strokes[i][::-1] if rev else strokes[i]
        out.append(s)
        cur = s[-1]
    return out


def _fmt(v):
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def fill_template(text, values):
    return re.sub(r"\{(\w+)\}", lambda m: _fmt(values[m.group(1)]) if m.group(1) in values else m.group(0), text)


def template_values(s):
    return {"z_up": s.z_up, "z_down": s.z_down, "z_park": s.z_up + 10, "z_feed": s.z_speed * 60,
            "travel_feed": s.travel_speed * 60, "draw_feed": s.draw_speed * 60,
            "bed_w": s.bed_w, "bed_h": s.bed_h, "mid_x": s.bed_w / 2, "probe_x": s.probe_x, "probe_y": s.probe_y}


def header_gcode(s):
    """The header, with {home} as the Home Z setting says."""
    seq = HOME_SEQUENCE if s.home_z else HOME_XY_SEQUENCE
    return fill_template(s.header.replace("{home}", seq), template_values(s))


def homes_z(text):
    """Whether G-code homes Z: G28 Z, or a bare G28 (all axes)."""
    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip().upper()
        if line.split()[:1] == ["G28"] and ("Z" in line or line == "G28"):
            return True
    return False


def home_gcode(s):
    return fill_template("G90\n" + HOME_SEQUENCE + "\nG0 Z{z_up} F{z_feed}", template_values(s))


def build_plan(strokes, page_w, page_h, s):
    """strokes: page coordinates. Returns a Plan with its G-code."""
    placed, page = place(strokes, page_w, page_h, s)
    placed = [simplify(st, s.min_seg) for st in placed]
    placed = [st for st in placed if len(st) >= 2]
    if s.optimize:
        placed = order_strokes(placed, start=(page[0], page[1]))
    tv = template_values(s)
    zf, tf, df = _fmt(tv["z_feed"]), _fmt(tv["travel_feed"]), _fmt(tv["draw_feed"])
    body = []    # (G-code line, estimated seconds from the start of the drawing once it is done)
    travels, draw_len, travel_len, lifts = [], 0.0, 0.0, 0
    pen = None  # last pen position while down
    last_xy = None
    lo = [math.inf, math.inf]
    hi = [-math.inf, -math.inf]
    ds, ts = max(s.draw_speed, 1e-6), max(s.travel_speed, 1e-6)
    t_z = abs(s.z_up - s.z_down) / max(s.z_speed, 1e-6)
    t = 0.0

    def nozzle(p):
        x, y = p[0] - s.pen_dx, p[1] - s.pen_dy
        lo[0], lo[1] = min(lo[0], x), min(lo[1], y)
        hi[0], hi[1] = max(hi[0], x), max(hi[1], y)
        return f"X{_fmt(x)} Y{_fmt(y)}"

    for st in placed:
        if pen is None or math.dist(pen, st[0]) > 1e-3:
            if pen is not None:
                t += t_z
                body.append((f"G0 Z{_fmt(s.z_up)} F{zf}", t))
            if last_xy is not None:
                travels.append((last_xy, st[0]))
                d = math.dist(last_xy, st[0])
                travel_len += d
                t += d / ts
            body.append((f"G0 {nozzle(st[0])} F{tf}", t))
            t += t_z
            body.append((f"G1 Z{_fmt(s.z_down)} F{zf}", t))
            lifts += 1
            first = True
        else:
            first = False
        prev = st[0]
        for p in st[1:]:
            d = math.dist(prev, p)
            draw_len += d
            t += d / ds
            body.append((f"G1 {nozzle(p)}" + (f" F{df}" if first else ""), t))
            first = False
            prev = p
        pen = last_xy = st[-1]
    if pen is not None:
        t += t_z
        body.append((f"G0 Z{_fmt(s.z_up)} F{zf}", t))
    seconds = t
    header = header_gcode(s)
    lines = [header.rstrip("\n")]
    lines += with_progress(body, seconds)
    lines.append(fill_template(s.footer, tv).rstrip("\n"))
    lines.append("M73 P100 R0")
    gcode = "\n".join(lines) + "\n"
    has = lo[0] != math.inf
    message = bounds_message(lo, hi, page, s) if has else ""
    oob = bool(message)
    plan = Plan(placed, travels, page, gcode, draw_len, travel_len, lifts, seconds, oob,
                tuple(lo) if has else (0.0, 0.0), tuple(hi) if has else (0.0, 0.0))
    if not s.home_z and homes_z(header):
        plan.notes.append("Home Z is off, but the header homes Z itself. Put {home} in its place "
                          "(or Reset to defaults) to skip it.")
    if oob:
        plan.bounds_message = message
        plan.notes.append(plan.bounds_message)
    if not placed:
        plan.notes.append("Nothing to draw: no visible stroked shapes in the selected layers.")
    plan.too_low = too_low(gcode, s.min_z)
    if plan.too_low:
        plan.notes.insert(0, too_low_message(plan.too_low, s.min_z))
    return plan


def bounds_message(lo, hi, page, s, what="drawing"):
    """Why the nozzle cannot go from lo to hi, and what to do about it. Empty when that stays over the bed.
    what: the thing being drawn or traced."""
    def mm(v):
        return f"{math.ceil(v * 10 - 1e-6) / 10:g} mm"

    def past(lo, hi):  # (side, how far past it, where to move the drawing)
        sides = [("left", -lo[0], "to the right"), ("right", hi[0] - s.bed_w, "to the left"),
                 ("front", -lo[1], "toward the back"), ("back", hi[1] - s.bed_h, "toward the front")]
        return [x for x in sides if x[1] > BOUNDS_TOL]

    out = past(lo, hi)
    if not out:
        return ""
    where = " and ".join(f"{mm(d)} past the {side} edge" for side, d, _ in out)
    offset = " ".join(f"{axis} {v:g}" for axis, v in (("X", s.pen_dx), ("Y", s.pen_dy)) if v)
    option = "\u201cAllow for the pen offset\u201d"
    _, _, reach_w, reach_h = reach(s)
    if offset:
        pen = past((lo[0] + s.pen_dx, lo[1] + s.pen_dy), (hi[0] + s.pen_dx, hi[1] + s.pen_dy))
        why = (f"The nozzle would go {where} of the bed, because of the pen offset ({offset} mm)"
               + (". " if pen else f": the {what} is on the bed, but partly out of the pen's reach. "))
    else:
        why = f"The {what} goes {where} of the bed. "
    if hi[0] - lo[0] > s.bed_w + BOUNDS_TOL or hi[1] - lo[1] > s.bed_h + BOUNDS_TOL or len({m for _, _, m in out}) > 2:
        fix = "It is too large: lower the scale, or use Fit to bed"
        return why + fix + (f" with {option} turned on." if offset and not s.allow_offset else ".")
    fix = "Move it " + " and ".join(f"{mm(d)} {move}" for _, d, move in out)
    if offset and s.center and not s.allow_offset and page[2] <= reach_w and page[3] <= reach_h:
        fix += f", or turn on {option} in Placement"
    return why + fix + "."


def with_progress(body, total):
    """The drawing's lines with what a Bambu printer reads to show a job: the marker that ends the
    preparation, a first layer, and M73 percent / minutes-left lines at each whole percent."""
    out = ["; ---- drawing ----",
           "M1002 gcode_claim_action : 0 ; preparation done: the printer shows the job as printing",
           f"M73 P0 R{math.ceil(total / 60)}",
           "M73 L1",
           "M991 S0 P0 ; notify layer change"]
    done = 0
    for line, t in body:
        out.append(line)
        pct = int(100 * t / total) if total > 0 else 100
        if pct > done and pct < 100:
            done = pct
            out.append(f"M73 P{pct} R{math.ceil(max(total - t, 0) / 60)}")
    return out


def too_low(text, min_z):
    """Moves that would send the nozzle below min_z: a list of (line number, z), first 1.
    Follows G90/G91. Z counts as unknown until it is set or homed; G28 itself (the nozzle probing
    the bed) is homing, not a move, and is allowed."""
    z = None
    absolute = True
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split(";", 1)[0].strip().upper()
        if not line:
            continue
        word = line.split()[0]
        if word == "G90":
            absolute = True
        elif word == "G91":
            absolute = False
        elif word == "G28":
            if "Z" in line or line == "G28":
                z = 0.0  # homed: the nozzle sits on the bed, lifted by the next move
        elif word == "G92":
            m = re.search(r"Z\s*([-+]?\d*\.?\d+)", line)
            if m:
                z = None  # a redefined origin: positions are no longer known
        elif word in ("G0", "G1", "G00", "G01"):
            m = re.search(r"Z\s*([-+]?\d*\.?\d+)", line)
            if not m:
                continue
            v = float(m.group(1))
            if absolute:
                z = v
            elif z is not None:
                z += v
            else:
                continue
            if z < min_z - 1e-9:
                out.append((n, round(z, 3)))
    return out


def too_low_message(bad, min_z):
    n, z = min(bad, key=lambda b: b[1])
    where = f"line {n}" + (f" and {len(bad) - 1} more" if len(bad) > 1 else "")
    return (f"The nozzle would go down to Z{z:g} ({where}), below the {min_z:g} mm minimum, and could "
            f"scratch the bed. Raise Down Z, or fix the G-code.")


_MOVE = re.compile(r"^\s*G([01])\b([^;]*)", re.I)
_ARG = re.compile(r"([XYZ])\s*([-+]?\d*\.?\d+)", re.I)


def preview_gcode(text, pen_down_below):
    """Strokes and travels from existing G-code, for the preview. Absolute G0/G1 moves only:
    the pen counts as down while Z is at or below pen_down_below."""
    x = y = 0.0
    z = math.inf
    strokes, travels, cur = [], [], None
    absolute = True
    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip().upper()
        if line.startswith("G91"):
            absolute = False
        elif line.startswith("G90"):
            absolute = True
        m = _MOVE.match(line)
        if not m:
            continue
        args = {k.upper(): float(v) for k, v in _ARG.findall(m.group(2))}
        if absolute:
            nx, ny = args.get("X", x), args.get("Y", y)
            z = args.get("Z", z)
        else:
            nx, ny = x + args.get("X", 0.0), y + args.get("Y", 0.0)
            if "Z" in args and z != math.inf:
                z += args["Z"]
        down = z <= pen_down_below
        if (nx, ny) != (x, y):
            if down:
                if cur is None:
                    cur = [(x, y)]
                    strokes.append(cur)
                cur.append((nx, ny))
            else:
                travels.append(((x, y), (nx, ny)))
        if not down:
            cur = None
        x, y = nx, ny
    return strokes, travels
