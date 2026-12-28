#!/usr/bin/env python3
"""Unit tests for the Snapmaker U1's part (no printer needed)."""
import configparser
import json
import os
import re
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extras"))
import afc_kiln_u1 as u1  # noqa: E402

TOOLS = {"T%d" % n: "e%d" % n for n in range(4)}
HEADS = {n: "e%d" % n for n in range(4)}


def sections(*path):
    c = configparser.RawConfigParser(strict=False, comment_prefixes=("#",),
                                     inline_comment_prefixes=("#",),
                                     delimiters=(":", "="))
    with open(os.path.join(*path), encoding="utf-8") as f:
        c.read_string(f.read())
    return {s: {k: re.sub(r"\s+", " ", v).strip() for k, v in c[s].items()}
            for s in c.sections()}


class ToolMap(unittest.TestCase):
    def plan(self, table, used=()):
        return u1.plan_tool_map(table, set(used), TOOLS, HEADS)

    def test_own_map_changes_nothing(self):
        self.assertEqual(self.plan([0, 1, 2, 3] + [0] * 28, [0, 1]), {})

    def test_one_and_swapped(self):
        self.assertEqual(self.plan([2, 1, 2, 3]), {"T0": "e2"})
        self.assertEqual(self.plan([3, 2, 1, 0]), {
            "T0": "e3", "T1": "e2", "T2": "e1", "T3": "e0"})

    def test_tools_above_three_only_if_used(self):
        table = [0, 1, 2, 3, 1] + [0] * 27
        self.assertEqual(self.plan(table), {})
        self.assertEqual(self.plan(table, [0, 4]), {"T4": "e1"})

    def test_nothing_usable(self):
        self.assertEqual(self.plan(None), {})
        self.assertEqual(self.plan([5, 1]), {})


class Filament(unittest.TestCase):
    CONFIG = {"filament_type": ["PETG", "NONE"],
              "filament_color_rgba": ["2564e8FF", "FFFFFFFF"],
              "filament_vendor": ["Snapmaker", "NONE"]}

    def test_read(self):
        self.assertEqual(u1.head_filament(self.CONFIG, 0),
                         ("PETG", "#2564E8", "Snapmaker"))
        # An unknown head is white on the U1; that is no color
        for index in (1, 7):
            self.assertEqual(u1.head_filament(self.CONFIG, index), ("", "", ""))

    def test_same(self):
        def lane(material, color):
            return types.SimpleNamespace(material=material, color=color)
        have = u1.head_filament(self.CONFIG, 0)
        self.assertTrue(u1.same_filament(lane("petg", "2564e8"), have))
        self.assertFalse(u1.same_filament(lane("PLA", "#2564E8"), have))
        self.assertFalse(u1.same_filament(lane("PETG", "#000000"), have))
        self.assertTrue(u1.same_filament(lane(None, ""), ("", "", "")))


class Lane:
    """What _runout touches"""
    class State:
        def __init__(self, name):
            self.name = name

    def __init__(self, loaded):
        self.name, self.tool_loaded = "e1", loaded
        self.status = Lane.State.NONE


Lane.State.NONE = Lane.State("none")
Lane.State.TOOLED = Lane.State("tooled")
Lane.State.LOADED = Lane.State("loaded")


class Runout(unittest.TestCase):
    def run_it(self, lane, acts=None):
        seen = []

        def afc(eventtime):
            seen.append(lane.status)
            if acts:
                lane.status = acts
        core = types.SimpleNamespace(
            printer=types.SimpleNamespace(get_reactor=lambda: None))
        u1.U1Part(core)._runout(lane, 1., afc)
        return seen[0]

    def test_loaded_lane_is_tooled_for_afc_only(self):
        lane = Lane(True)
        self.assertIs(self.run_it(lane), Lane.State.TOOLED)
        self.assertIs(lane.status, Lane.State.NONE)

    def test_afc_status_kept(self):
        lane = Lane(True)
        self.run_it(lane, acts=Lane.State.LOADED)
        self.assertIs(lane.status, Lane.State.LOADED)

    def test_empty_lane_left_alone(self):
        self.assertIs(self.run_it(Lane(False)), Lane.State.NONE)


KNOWN = ["Basic", "Matte", "Silk", "HF", "95A", "95A HF", "Full Spectrum"]


class SubType(unittest.TestCase):
    def test_from_the_name(self):
        for name, want in (("PLA Matte Black", "Matte"),
                           ("PLA-Silk Gold", "Silk"),
                           ("TPU 95A HF", "95A HF"), ("TPU 95A", "95A"),
                           ("PLA full spectrum", "Full Spectrum"),
                           ("PLA Silky", "Basic"), (None, "Basic")):
            self.assertEqual(u1.sub_type(name, KNOWN, "NONE"), want, name)

    def test_the_tags_is_kept(self):
        self.assertEqual(u1.sub_type("Jet Black", KNOWN, "SnapSpeed"),
                         "SnapSpeed")


class SpoolOnU1(unittest.TestCase):
    """A lane's spool and the U1's print_task_config"""
    def setUp(self):
        self.printing = False
        self.cleared, self.saved = [], []
        self.config = {"filament_type": ["PLA"], "filament_vendor": ["Sunlu"],
                       "filament_sub_type": ["Silk"], "filament_soft": [False],
                       "filament_color_rgba": ["FF0000FF"]}
        self.task = types.SimpleNamespace(print_task_config=self.config)
        self.lane = types.SimpleNamespace(
            name="e0", lane_extruder_index=0, spool_id=7, material="PETG",
            color="#00FF00", filament_name="", spool_vendor="", load_state=True,
            remember_spool=False, sent=0,
            extruder_obj=types.SimpleNamespace(tool_start_state=False))
        self.lane.send_lane_data = lambda: None

        def write(lane):        # as AFC: a new table, no sub-type
            self.writes += 1
            new = {k: list(v) for k, v in self.task.print_task_config.items()}
            new["filament_type"][0] = lane.material
            new["filament_color_rgba"][0] = lane.color.lstrip("#") + "FF"
            new["filament_sub_type"][0] = "NONE"
            self.task.print_task_config = new
        self.writes = 0
        spool = types.SimpleNamespace(
            set_snapmaker_filament_params=write,
            clear_values=lambda lane: (
                self.cleared.append(lane.name),
                setattr(lane, "spool_id", None), setattr(lane, "material", ""),
                setattr(lane, "color", "")))
        params = types.SimpleNamespace(
            get_is_soft=lambda vendor, material, sub: material == "TPU")
        core = types.SimpleNamespace(printer=types.SimpleNamespace(
            get_reactor=lambda: None,
            lookup_object=lambda name, default=None: params))
        self.part = u1.U1Part(core)
        self.part.task = self.task
        self.part.afc = types.SimpleNamespace(
            spool=spool, in_toolchange=False, save_vars=lambda: None,
            function=types.SimpleNamespace(is_printing=lambda: self.printing))
        self.part._save_task = lambda: self.saved.append(1)
        self.part._hook_filament_info()
        self.part.sub_types = KNOWN

    def now(self, key):
        return self.task.print_task_config[key][0]

    def polls(self, n, there=True):
        for _ in range(n):
            self.part._check_filament(self.lane, {"filament_detected": there})
            self.part._check_out(self.lane, {"filament_detected": there})

    def test_shown_after_a_while_and_once(self):
        self.polls(u1.DIFFERENT_POLLS - 1)
        self.assertEqual(self.writes, 0)
        self.polls(20)
        self.assertEqual(self.writes, 1)
        self.assertEqual((self.now("filament_type"),
                          self.now("filament_sub_type")), ("PETG", "Basic"))
        self.assertTrue(self.saved)

    def test_not_while_printing(self):
        self.printing = True
        self.polls(20)
        self.assertEqual(self.writes, 0)

    def test_soft(self):
        self.lane.material = "TPU"
        self.polls(u1.DIFFERENT_POLLS)
        self.assertIs(self.now("filament_soft"), True)

    def test_same_type_keeps_the_tags_sub_type(self):
        self.lane.material = "PLA"
        self.part.afc.spool.set_snapmaker_filament_params(self.lane)
        self.assertEqual(self.now("filament_sub_type"), "Silk")

    def test_only_the_sub_type_differs(self):
        """The tag was read again after AFC had written the spool"""
        self.lane.material, self.lane.color = "PLA", "#FF0000"
        self.lane.filament_name = "PLA Matte Red"
        self.polls(20)
        self.assertEqual((self.writes, self.now("filament_sub_type")),
                         (1, "Matte"))
        self.lane.filament_name = "Red"     # says nothing: the tag's stays
        self.polls(20)
        self.assertEqual(self.writes, 1)

    def test_cleared_lane_takes_the_u1s(self):
        self.polls(u1.DIFFERENT_POLLS + 1)
        self.lane.spool_id, self.lane.material = None, ""
        self.polls(1)
        self.polls(1)
        self.assertEqual(self.lane.material, "PETG")

    def test_pulled_out(self):
        self.polls(u1.OUT_POLLS - 1, there=False)
        self.assertEqual(self.cleared, [])
        self.polls(10, there=False)     # and the U1's record doesn't return
        self.assertEqual(self.cleared, ["e0"])
        self.assertEqual(self.lane.material, "")

    def test_kept_while_in_the_head_or_wanted(self):
        self.lane.extruder_obj.tool_start_state = True
        self.polls(5, there=False)
        self.lane.extruder_obj.tool_start_state = False
        self.lane.remember_spool = True
        self.polls(5, there=False)
        self.assertEqual(self.cleared, [])


class Files(unittest.TestCase):
    AFC = os.path.join(ROOT, "AFC-Klipper-Add-On", "templates")
    OWN = {"gcode_macro _AFC_KILN_UNLOAD"}

    def setUp(self):
        if not os.path.isdir(self.AFC):
            self.skipTest("no AFC checkout")
        self.cfg = sections(ROOT, "printers", "u1.cfg")

    def test_macros_are_afcs(self):
        theirs = {s: v for s, v in sections(
            self.AFC, "u1_macros", "Snapmaker_macros.cfg").items()
            if s.startswith("gcode_macro")}
        ours = {s: v for s, v in self.cfg.items()
                if s.startswith("gcode_macro") and s not in self.OWN}
        self.assertEqual(ours, theirs)

    def test_heads_are_afcs(self):
        theirs = sections(self.AFC, "AFC_Hardware_U1.cfg")
        for n in range(4):
            ours = dict(self.cfg["AFC_extruder e%d" % n])
            self.assertEqual(ours.pop("custom_unload_cmd"), "_AFC_KILN_UNLOAD")
            self.assertEqual(ours, theirs["AFC_extruder e%d" % n])

    def test_plugin_lists_the_printer(self):
        with open(os.path.join(ROOT, "plugin.json")) as f:
            plugin = json.load(f)
        self.assertIn("snapmaker,u1", plugin["devices"])
        self.assertIn("printers/u1.cfg", plugin["parts"])


if __name__ == "__main__":
    unittest.main()
