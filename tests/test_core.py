import io
import json
import math
import unittest
import zipfile

from plotter.gcode import Settings, build_plan, fit_scale, order_strokes, place, preview_gcode
from plotter.printer import Printer, make_3mf
from plotter.svgload import load_svg, parse_length, strokes_of

# Same shape as attractor-plotter's export: mm page, a paper layer, one pen layer.
ATTRACTOR_SVG = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
 width="297mm" height="210mm" viewBox="0 0 297 210">
<g id="paper" inkscape:groupmode="layer" inkscape:label="paper">
<rect width="297" height="210" fill="#fff"/>
<rect x="0.15" y="0.15" width="296.7" height="209.7" fill="none" stroke="#000" stroke-width="0.3"/>
</g>
<g id="layer1" inkscape:groupmode="layer" inkscape:label="1" fill="none" stroke="#123456" stroke-width="0.3">
<path d="M10,10 L20,10 L20,20"/>
<path d="M100,100 L110,100"/>
</g>
</svg>"""


class SvgTests(unittest.TestCase):
    def test_lengths(self):
        self.assertAlmostEqual(parse_length("210mm"), 210)
        self.assertAlmostEqual(parse_length("1in"), 25.4)
        self.assertAlmostEqual(parse_length("96"), 25.4)
        self.assertIsNone(parse_length("100%"))

    def test_attractor_export(self):
        d = load_svg(ATTRACTOR_SVG)
        self.assertEqual((d.width, d.height), (297, 210))
        self.assertEqual([L.name for L in d.layers], ["paper", "1"])
        paper, pen = d.layers
        self.assertEqual(len(strokes_of(paper, False)), 1)  # the outline; the filled background is fill-only
        self.assertEqual(len(strokes_of(paper, True)), 2)
        self.assertEqual(d.fill_only, 1)
        self.assertEqual(pen.color, "#123456")
        self.assertEqual(strokes_of(pen, False)[0], [(10, 10), (20, 10), (20, 20)])

    def test_viewbox_and_transforms(self):
        svg = """<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 200 100">
        <g transform="translate(10,0)"><line x1="0" y1="0" x2="20" y2="0" stroke="black"/></g>
        <circle cx="100" cy="50" r="20" style="stroke:red;fill:none"/>
        <text>hi</text></svg>"""
        d = load_svg(svg)
        line, circle = strokes_of(d.layers[0], False)
        self.assertEqual(line, [(5.0, 0.0), (15.0, 0.0)])  # translate in user units, then 0.5 mm per unit
        radii = [math.dist(p, (50, 25)) for p in circle]
        self.assertTrue(all(abs(r - 10) < 1e-6 for r in radii))
        self.assertGreater(len(circle), 100)  # 62.8 mm of circle in 0.25 mm segments
        self.assertEqual(d.warnings, ["1 text element ignored (convert to paths to plot)"])

    def test_hidden_and_defs(self):
        svg = """<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" viewBox="0 0 10 10">
        <defs><path d="M0,0 L5,5" stroke="black"/></defs>
        <g style="display:none"><path d="M0,0 L5,5" stroke="black"/></g>
        <path d="M0,0 L5,5" stroke="black" visibility="hidden"/>
        <path d="M1,1 Q5,9 9,1" stroke="black"/></svg>"""
        d = load_svg(svg)
        strokes = strokes_of(d.layers[0], False)
        self.assertEqual(len(strokes), 1)
        self.assertEqual(strokes[0][0], (1, 1))
        self.assertEqual(strokes[0][-1], (9, 1))


class PlanTests(unittest.TestCase):
    def test_place_flips_y_and_centres(self):
        s = Settings(bed_w=200, bed_h=200)
        (st,), page = place([[(0, 0), (100, 50)]], 100, 50, s)
        self.assertEqual(page, (50, 75, 100, 50))
        self.assertEqual(st, [(50, 125), (150, 75)])  # page top-left -> back-left of the page area

    def test_rotate(self):
        s = Settings(bed_w=200, bed_h=200, center=False)
        s.rotate = True
        (st,), page = place([[(0, 0), (100, 0)]], 100, 50, s)
        self.assertEqual(page[2:], (50, 100))
        # the page's top edge becomes its right edge, running top to bottom
        self.assertEqual(st, [(50, 100), (50, 0)])

    def test_fit(self):
        s = Settings()  # A1 bed 256 x 256, 5 mm margin
        self.assertEqual(fit_scale(297, 210, s), 82.8)
        s.scale = fit_scale(297, 210, s)
        plan = build_plan([[(0, 0), (297, 210)]], 297, 210, s)
        self.assertFalse(plan.out_of_bounds)
        s.scale = 100
        self.assertTrue(build_plan([[(0, 0), (297, 210)]], 297, 210, s).out_of_bounds)

    def test_order_strokes(self):
        strokes = [[(100, 0), (90, 0)], [(0, 0), (10, 0)], [(50, 0), (11, 0)]]
        out = order_strokes(strokes, start=(0, 0))
        self.assertEqual(out, [[(0, 0), (10, 0)], [(11, 0), (50, 0)], [(90, 0), (100, 0)]])

    def test_order_many(self):
        import random
        rnd = random.Random(1)
        strokes = [[(rnd.uniform(0, 200), rnd.uniform(0, 200)), (rnd.uniform(0, 200), rnd.uniform(0, 200))]
                   for _ in range(3000)]
        out = order_strokes(strokes)
        self.assertEqual(len(out), 3000)
        self.assertEqual(sorted(map(lambda s: tuple(sorted(s)), out)), sorted(map(lambda s: tuple(sorted(s)), strokes)))

    def test_gcode(self):
        s = Settings(bed_w=100, bed_h=100, z_up=3, z_down=0.5, pen_dx=10, pen_dy=-5, optimize=False)
        plan = build_plan([[(0, 0), (10, 0)], [(10, 0), (10, 10)], [(50, 50), (60, 50)]], 100, 100, s)
        body = plan.gcode.split("G0 Z3 F600 ; pen up\n", 1)[1]
        moves = [l for l in body.splitlines() if l.startswith(("G0", "G1"))]
        self.assertEqual(moves[:7], [
            "G0 X-10 Y105 F9000", "G1 Z0.5 F600", "G1 X0 Y105 F2400",
            "G1 X0 Y95",  # second stroke continues without lifting
            "G0 Z3 F600", "G0 X40 Y55 F9000", "G1 Z0.5 F600"])
        self.assertEqual(plan.lifts, 2)
        self.assertAlmostEqual(plan.draw_len, 30)
        self.assertTrue(plan.out_of_bounds)  # pen offset pushes the nozzle off the bed
        strokes, travels = preview_gcode(plan.gcode, 1.75)
        self.assertEqual(len(strokes), 2)
        self.assertEqual(strokes[0][0], (-10, 105))

    def test_allow_for_pen_offset(self):
        from plotter.gcode import reach
        s = Settings(pen_dy=-20)
        self.assertEqual(reach(s), (0, 0, 256, 236))
        self.assertEqual(reach(Settings(pen_dx=5, pen_dy=10)), (5, 10, 251, 246))
        square = [[(0, 0), (230, 230)]]
        self.assertTrue(build_plan(square, 230, 230, s).out_of_bounds)  # centred on the bed: pen at 13-243
        s.allow_offset = True
        plan = build_plan(square, 230, 230, s)
        self.assertEqual(plan.page, (13, 3, 230, 230))
        self.assertFalse(plan.out_of_bounds)
        s.scale = fit_scale(300, 300, s)
        plan = build_plan([[(0, 0), (300, 300)]], 300, 300, s)
        self.assertFalse(plan.out_of_bounds)
        self.assertGreater(plan.page[3], 225)  # 236 less the two margins

    def test_bounds_message(self):
        def msg(size, **kw):
            return build_plan([[(0, 0), (size, size)]], size, size, Settings(**kw)).bounds_message
        self.assertEqual(msg(100), "")
        m = msg(230, pen_dy=-20)
        self.assertIn("7 mm past the back edge of the bed, because of the pen offset (Y -20 mm)", m)
        self.assertIn("the drawing is on the bed", m)
        self.assertIn("Move it 7 mm toward the front, or turn on \u201cAllow for the pen offset\u201d", m)
        m = msg(100, center=False, origin_x=160, origin_y=-3)
        self.assertEqual(m, "The drawing goes 4 mm past the right edge and 3 mm past the front edge of the bed. "
                            "Move it 4 mm to the left and 3 mm toward the back.")
        self.assertIn("too large", msg(300))
        self.assertIn("too large", msg(300, pen_dy=-20))
        self.assertNotIn("too large", msg(240, pen_dy=-20))

    def test_homing_order(self):
        from plotter.gcode import home_gcode
        s = Settings(probe_x=100, probe_y=90)
        for text in (build_plan([[(0, 0), (1, 1)]], 10, 10, s).gcode, home_gcode(s)):
            lines = [l.split(";")[0].strip() for l in text.splitlines()]
            self.assertNotIn("G28", lines)  # never a bare G28
            xy, move, z = lines.index("G28 X Y"), lines.index("G0 X100 Y90 F9000"), lines.index("G28 Z")
            self.assertLess(xy, move)
            self.assertLess(move, z)

    def test_home_z_off_homes_x_and_y_only(self):
        from plotter.gcode import home_gcode, homes_z, too_low
        s = Settings(home_z=False)
        plan = build_plan([[(0, 0), (1, 1)]], 10, 10, s)
        lines = [l.split(";")[0].strip() for l in plan.gcode.splitlines()]
        self.assertFalse(homes_z(plan.gcode))
        self.assertNotIn("G28 Z", lines)
        self.assertNotIn("G0 X128 Y128 F9000", lines)  # no trip to the probe point
        lift, xy, up = lines.index("G1 Z5 F600"), lines.index("G28 X Y"), lines.index("G0 Z5 F600")
        self.assertEqual(lines[lift - 1], "G91")       # lifted relative to wherever Z was set up
        self.assertLess(lift, xy)                        # pen clear before X and Y move
        self.assertLess(xy, up)
        self.assertEqual(too_low(plan.gcode, s.min_z), [])
        self.assertFalse(plan.notes)
        self.assertTrue(homes_z(home_gcode(s)))         # the Home button still homes Z

    def test_home_z_off_with_a_header_that_homes_z(self):
        s = Settings(home_z=False, header="G28 X Y\nG28 Z\nG0 Z5\n")
        plan = build_plan([[(0, 0), (1, 1)]], 10, 10, s)
        self.assertTrue(any("header homes Z itself" in n for n in plan.notes))

    def test_header_saved_before_home_z_is_upgraded(self):
        from plotter.gcode import HOME_SEQUENCE
        saved = ("; BambuDraw\nG21 ; millimetres\nG90 ; absolute coordinates\n" + HOME_SEQUENCE
                 + "\nG0 Z{z_up} F{z_feed} ; pen up\n")
        s = Settings.from_dict({"header": saved, "home_z": False})
        self.assertEqual(s.header, Settings().header)
        self.assertNotIn("G28 Z", build_plan([[(0, 0), (1, 1)]], 10, 10, s).gcode)

    def test_too_low(self):
        from plotter.gcode import too_low
        self.assertEqual(too_low("G90\nG28\nG0 Z5\nG1 Z2\n", 1), [])
        self.assertEqual(too_low("G90\nG28 Z\nG0 Z5\nG1 Z0.5\n", 1), [(4, 0.5)])
        self.assertEqual(too_low("G1 Z0\n", 1), [(1, 0)])                  # absolute, Z known from the move
        self.assertEqual(too_low("G91\nG1 Z-5\n", 1), [])                  # relative with unknown Z: cannot tell
        self.assertEqual(too_low("G28 Z\nG0 Z3\nG91\nG1 Z-2.5\n", 1), [(4, 0.5)])
        self.assertEqual(too_low("G28 X Y\nG91\nG1 Z5\nG90\nG28 Z\nG0 Z5\n", 1), [])  # the homing sequence

    def test_plan_blocks_low_pen(self):
        s = Settings(z_down=0.0)
        plan = build_plan([[(0, 0), (10, 10)]], 100, 100, s)
        self.assertTrue(plan.too_low)
        self.assertIn("scratch the bed", plan.notes[0])
        ok = build_plan([[(0, 0), (10, 10)]], 100, 100, Settings())
        self.assertFalse(ok.too_low)
        self.assertEqual((ok.nozzle_min, ok.nozzle_max), ((78, 168), (88, 178)))  # 100 mm page centred on 256

    def test_progress_markers(self):
        s = Settings(draw_speed=10, optimize=False)
        plan = build_plan([[(i, 0) for i in range(101)], [(i, 50) for i in range(101)]], 100, 100, s)
        lines = plan.gcode.splitlines()
        claim = lines.index("M1002 gcode_claim_action : 0 ; preparation done: the printer shows the job as printing")
        self.assertLess(lines.index("G28 Z ; home Z here, with the nozzle as the probe"), claim)  # after the start
        self.assertEqual(lines[claim + 1], f"M73 P0 R{math.ceil(plan.seconds / 60)}")
        pcts = [int(l.split()[1][1:]) for l in lines if l.startswith("M73 P")]
        self.assertEqual(pcts, sorted(pcts))  # only goes up
        self.assertEqual(pcts[-1], 100)
        self.assertGreater(len(pcts), 50)
        self.assertEqual(lines[-1], "M73 P100 R0")

    def test_thumbnail(self):
        from plotter.thumbnail import render
        png = render([[(0, 0), (100, 100)], [(0, 100), (100, 0)]], (0, 0, 100, 100), size=64)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        import struct, zlib
        w, h = struct.unpack(">II", png[16:24])
        self.assertEqual((w, h), (64, 64))
        raw = zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])
        self.assertEqual(len(raw), 64 * (64 * 4 + 1))
        alpha = raw[32 * (64 * 4 + 1) + 1 + 32 * 4 + 3]  # the centre, where the lines cross
        self.assertGreater(alpha, 100)

    def test_settings_roundtrip(self):
        s = Settings(z_up=7)
        self.assertEqual(Settings.from_dict({**s.to_dict(), "unknown": 1}).z_up, 7)

    def test_old_default_header_and_footer_are_upgraded(self):
        # as saved by the first version: plain G28, and parked at the end of X by the filament cutter
        saved = {"header": "; Bambu Plotter\nG21 ; millimetres\nG90 ; absolute coordinates\n"
                           "G28 ; home all axes. Replace this if homing would hit the pen\nG0 Z{z_up} F{z_feed} ; pen up\n",
                 "footer": "G0 Z{z_park} F{z_feed} ; lift the pen clear\n"
                           "G0 X{bed_w} Y{bed_h} F{travel_feed} ; move out of the way\nM400 ; wait for the moves to finish\n"}
        s = Settings.from_dict(saved)
        self.assertEqual((s.header, s.footer), (Settings().header, Settings().footer))
        g = build_plan([[(10, 10), (20, 20)]], 100, 100, Settings.from_dict(saved)).gcode
        self.assertIn("G28 X Y", g)
        self.assertNotIn("\nG28 ;", g)
        self.assertIn("G0 X128 Y256", g)
        self.assertNotIn("X256 Y256", g)

    def test_edited_header_and_footer_are_kept(self):
        mine = {"header": "; mine\nG28 X Y\n", "footer": "G0 X0 Y0\n"}
        s = Settings.from_dict(mine)
        self.assertEqual((s.header, s.footer), (mine["header"], mine["footer"]))


class FakeClient:
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload):
        self.sent.append((topic, json.loads(payload)))

        class Info:
            rc = 0
        return Info()


class PrinterTests(unittest.TestCase):
    def setUp(self):
        self.p = Printer("1.2.3.4", "SERIAL", "code")
        self.p._client, self.p.connected = FakeClient(), True
        self.uploads = []
        self.p.upload = lambda data, name, progress=None: self.uploads.append((name, data))

    def test_gcode_file(self):
        self.p.send_and_start("G28\n", name="x")
        self.assertEqual(self.uploads, [("x.gcode", b"G28\n")])
        topic, msg = self.p._client.sent[-1]
        self.assertEqual(topic, "device/SERIAL/request")
        self.assertEqual(msg["print"]["command"], "gcode_file")
        self.assertEqual(msg["print"]["param"], "/sdcard/x.gcode")

    def test_project_file(self):
        self.p.send_and_start("G28\n", name="x", method="project_file")
        name, data = self.uploads[0]
        self.assertEqual(name, "x.gcode.3mf")
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertEqual(z.read("Metadata/plate_1.gcode"), b"G28\n")
        self.assertNotIn("Metadata/plate_1.png", z.namelist())
        self.assertIn('key="prediction" value="0"', z.read("Metadata/slice_info.config").decode())
        msg = self.p._client.sent[-1][1]["print"]
        self.assertEqual(msg["url"], "file:///sdcard/x.gcode.3mf")
        self.p.send_and_start("G28\n", name="y", method="project_file", thumbnail=b"PNG", seconds=754.4)
        z = zipfile.ZipFile(io.BytesIO(self.uploads[-1][1]))
        self.assertEqual(z.read("Metadata/plate_1.png"), b"PNG")
        self.assertIn('key="prediction" value="754"', z.read("Metadata/slice_info.config").decode())
        self.assertEqual(msg["md5"], make_3mf(b"G28\n")[1])

    def test_status_merge(self):
        seen = []
        self.p.on_status = seen.append

        class Msg:
            payload = json.dumps({"print": {"gcode_state": "RUNNING", "mc_percent": 12}}).encode()
        self.p._on_message(None, None, Msg)
        Msg.payload = json.dumps({"print": {"mc_percent": 13}}).encode()
        self.p._on_message(None, None, Msg)
        self.assertEqual(seen[-1], {"gcode_state": "RUNNING", "mc_percent": 13})


if __name__ == "__main__":
    unittest.main()
