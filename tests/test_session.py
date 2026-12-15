import json
import tempfile
import unittest
from pathlib import Path

from plotter.session import Session
from tests.test_core import ATTRACTOR_SVG


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "settings.json"
        self.events = []
        self.s = Session(self.events.append, config_file=self.cfg)

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_svg_fits_and_skips_paper(self):
        r = self.s.load_text("a.svg", ATTRACTOR_SVG)
        self.assertEqual(r["kind"], "svg")
        self.assertTrue(r["fitted"])  # A4 landscape is wider than the bed
        self.assertEqual(r["settings"]["scale"], 82.8)
        layers = {L["name"]: L for L in r["drawing"]["layers"]}
        self.assertFalse(layers["paper"]["on"])
        self.assertTrue(layers["1"]["on"])
        self.assertEqual(layers["paper"]["fill"], 1)

    def test_update_returns_preview(self):
        self.s.load_text("a.svg", ATTRACTOR_SVG)
        r = self.s.update({"scale": 50})
        self.assertEqual(len(r["strokes"]), 2)
        self.assertEqual(r["stats"]["lifts"], 2)
        self.assertFalse(r["oob"])
        r = self.s.update({}, layers_on={"paper": True})
        self.assertEqual(len(r["strokes"]), 3)  # plus the page outline

    def test_gcode_file(self):
        r = self.s.load_text("x.gcode", "G90\nG0 X10 Y10 Z5\nG1 Z0\nG1 X20 Y10\nG0 Z5\n")
        self.assertEqual(r["kind"], "gcode")
        u = self.s.update({})
        self.assertEqual(u["strokes"], [[10, 10, 20, 10]])
        self.assertTrue(self.s.current_gcode().startswith("G90"))

    def test_bad_file(self):
        self.assertIn("error", self.s.load_text("bad.svg", "<svg"))

    def test_send_needs_drawing_and_printer(self):
        self.assertIn("Nothing to plot", self.s.check_send()["error"])
        self.s.load_text("a.svg", ATTRACTOR_SVG)
        self.s.update({})
        self.assertIn("Connect", self.s.check_send()["error"])
        self.assertIn("Connect", self.s.jog("home")["error"])
        self.assertIn("error", self.s.connect({"ip": "", "serial": "", "code": ""}))

    def test_out_of_reach_says_why(self):
        self.s.load_text("a.svg", ATTRACTOR_SVG)
        r = self.s.update({"center": False, "origin_y": 200, "pen_dy": -20})
        self.assertTrue(r["oob"])
        self.assertIn("pen offset (Y -20 mm)", self.s.check_send()["error"])
        self.assertIn(self.s.check_send()["error"], r["notes"])

    def test_trace_page_stays_over_the_bed(self):
        sent = []

        class FakePrinter:
            connected, state = True, {}
            gcode_line = staticmethod(sent.append)
        self.s.printer = FakePrinter()
        self.s.load_text("a.svg", ATTRACTOR_SVG)
        r = self.s.update({"center": False, "origin_x": 5, "pen_dy": -20})
        back = 236 - r["page"][3]  # the page's back edge at the limit of the pen's reach
        self.s.update({"origin_y": back + 10})
        err = self.s.jog("outline")["error"]
        self.assertIn("10 mm past the back edge of the bed, because of the pen offset (Y -20 mm): the page is on", err)
        self.assertEqual(sent, [])
        self.s.update({"origin_y": back + 0.004})  # positions are rounded to 0.01 mm
        self.assertEqual(self.s.jog("outline"), {"ok": True})
        self.assertEqual(len(sent), 1)
        self.s.update({"origin_y": 0, "pen_dy": 0, "origin_x": -3})
        self.assertIn("The page goes 3 mm past the left edge", self.s.jog("outline")["error"])
        self.assertEqual(len(sent), 1)
        self.s.printer = None

    def test_low_nozzle_refused(self):
        self.s.load_text("a.svg", ATTRACTOR_SVG)
        r = self.s.update({"z_down": 0.5, "min_z": 1})
        self.assertTrue(r["too_low"])
        self.assertIn("scratch the bed", self.s.check_send()["error"])
        self.assertFalse(self.s.update({"z_down": 1.5})["too_low"])
        # manual commands are checked before anything goes out
        self.assertIn("below", self.s.gcode_line("G1 Z0.2")["error"])
        self.assertIn("relative", self.s.gcode_line("G91\nG1 Z-3")["error"])
        self.assertIn("Connect", self.s.gcode_line("G0 Z10")["error"])  # fine, just no printer
        self.assertIn("Connect", self.s.jog("home")["error"])
        # a G-code file that goes to Z0 is flagged too
        self.s.load_text("x.gcode", "G28\nG0 Z5\nG1 Z0\nG1 X10\n")
        self.assertTrue(self.s.update({})["too_low"])

    def test_saved_soon_without_closing(self):
        self.s._save_soon = lambda delay=1.0: Session._save_soon(self.s, 0.05)
        self.s.update({"min_z": 1.7})
        import time
        time.sleep(0.3)
        self.assertEqual(json.loads(self.cfg.read_text())["plot"]["min_z"], 1.7)

    def test_progress_from_line_number(self):
        class FakePrinter:
            ip, error, connected = "1.2.3.4", None, True
            state = {"gcode_state": "PREPARE", "mc_percent": 0, "mc_remaining_time": 0, "mc_print_line_number": "250"}
        self.s.printer = FakePrinter()
        self.s.sent = {"lines": 1000, "seconds": 600}
        st = self.s._status()
        self.assertEqual((st["pct"], st["remaining"]), (25, 8))  # 75% of 10 min left
        FakePrinter.state = {**FakePrinter.state, "gcode_state": "RUNNING", "mc_percent": 40, "mc_remaining_time": 5}
        st = self.s._status()
        self.assertEqual((st["pct"], st["remaining"]), (40, 5))  # the printer's own numbers win
        self.s.printer = None

    def test_old_settings_brought_over_once(self):
        from plotter.session import bring_over_old_settings
        old = Path(self.tmp.name) / "BambuPlotter" / "settings.json"
        new = Path(self.tmp.name) / "BambuDraw" / "settings.json"
        old.parent.mkdir()
        old.write_text('{"plot": {"min_z": 1.3}}')
        self.assertTrue(bring_over_old_settings(new, old))
        self.assertEqual(json.loads(new.read_text())["plot"]["min_z"], 1.3)
        old.write_text('{"plot": {"min_z": 9}}')
        self.assertFalse(bring_over_old_settings(new, old))  # never overwrites the new settings
        self.assertEqual(json.loads(new.read_text())["plot"]["min_z"], 1.3)

    def test_settings_persist(self):
        self.s.update({"z_up": 4.5})
        self.s.set_conn({"ip": "10.0.0.2", "bogus": "x"})
        saved = json.loads(self.cfg.read_text())
        self.assertEqual(saved["plot"]["z_up"], 4.5)
        self.assertEqual(saved["printer"]["ip"], "10.0.0.2")
        self.assertNotIn("bogus", saved["printer"])
        again = Session(lambda e: None, config_file=self.cfg)
        self.assertEqual(again.init()["settings"]["z_up"], 4.5)


if __name__ == "__main__":
    unittest.main()
