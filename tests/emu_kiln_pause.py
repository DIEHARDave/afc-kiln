"""Loading a lane while a print is paused, or after a tool change that
failed in a print, then RESUME.

Same emulator and options as emu_kiln_afc.py, with Kiln's own pause and
resume macros (kiln_files/pause.cfg: a pause parks the head over the purge
box). Every toolhead move is recorded and checked.

    python3 tests/emu_kiln_pause.py --klipper ~/kiln-klipper \\
        --afc /mnt/d/Dev/3D-Printing/AFC-Klipper-Add-On \\
        --emu /mnt/d/Dev/3D-Printing/KILN_IFSJacker/emulator \\
        --python ~/klippy-test-env/bin/python
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import emu_kiln_afc as emu  # noqa: E402
from emu_kiln_afc import HERE, IFS_CTL, WORK, afc, check, ifs, lane, wait_for  # noqa: E402

MOVES = os.path.join(WORK, "moves.jsonl")
BOX = [52.5, 229.0]
CFG = """
[emu_moves]
file: %s

[stepper_y]
position_max: 232

[stepper_z]
position_endstop: 215

[ifs]
select_timeout: 3
# As Kiln's: to the purge box, then back to where the swap started
before_gcode:
  SAVE_GCODE_STATE NAME=ifs_swap
  G91
  G1 Z5 F800
  G90
  G1 X52.5 Y229 F12000
after_gcode:
  RESTORE_GCODE_STATE NAME=ifs_swap MOVE=1 MOVE_SPEED=50

[gcode_macro _PURGE_BOX_POS]
variable_dx: 0.0
variable_dy: 0.0
variable_x: 52.5
variable_y: 229.0
gcode:

[gcode_macro _NOZZLE_BRUSH]
gcode:

""" % (MOVES,)
PRINT = """G90
M83
T0
G1 Z0.4 F600
G1 X100 Y100 F6000
G1 X110 Y100 E2 F600
%sG1 X120 Y100 E2 F600
G1 X130 Y100 E2 F600
TEST_SLEEP S=1
""" % ("TEST_SLEEP S=.25\n" * 40,)
# Slot 4, then a change to slot 3
SWAP = PRINT.replace("T0\n", "T3\n").replace(
    "TEST_SLEEP S=.25\nG1 X120", "TEST_SLEEP S=.25\nT2\nG1 X120")
NEXT = """G90
M83
T0
G1 Z20 F600
G1 X50 Y50 F6000
G1 X60 Y50 E2 F600
T1
G1 X70 Y50 E2 F600
"""

def moves(start=0):
    return [json.loads(line) for line in open(MOVES).read().splitlines()][start:]

def fed(mv, y, z):
    """[(x, filament)] of the print's moves at y and z."""
    return [(b[0], round(b[3] - a[3], 2)) for a, b in zip(mv, mv[1:])
            if abs(b[1] - y) < .01 and abs(b[2] - z) < .01
            and abs(a[1] - y) < .01 and abs(a[2] - z) < .01 and b[0] - a[0] > 5]

def state(api):
    return api.query("print_stats")["print_stats"]["state"]

def start(api, text, name):
    open(os.path.join(WORK, "gcodes", name), "w").write(text)
    n = len(moves())
    ok, err, _ = api.gcode("SDCARD_PRINT_FILE FILENAME=%s" % (name,))
    if not ok:
        check("%s starts" % name, False, err)
    return n

def at_part(n):
    """The first line of the part is printed, the sleeps run."""
    return wait_for(lambda: any(m[:2] == [110, 100] for m in moves(n)), 60)

def finish(api):
    return wait_for(lambda: state(api) in ("complete", "error", "cancelled"), 90)

def load(api, what, n_lane):
    name = "lane%d" % n_lane
    n = len(moves())
    ok, err, _ = api.gcode("CHANGE_TOOL LANE=%s" % name)
    check("%s: %s loaded during the pause" % (what, name),
          ok and afc(api).get("current_load") == name and ifs(api).get("channel") == n_lane,
          err or (afc(api).get("current_load"), ifs(api).get("channel")))
    low = [m for m in moves(n) if m[2] < 5]
    check(what + ": the head doesn't go to the part", not low, low[:3])
    end = moves()[-1]
    check(what + ": the head is back over the purge box", end[:2] == BOX, end)
    check(what + ": still paused, AFC idle", state(api) == "paused"
          and afc(api).get("current_state") == "Idle",
          (state(api), afc(api).get("current_state")))

def resume(api, what):
    n = len(moves())
    ok, err, _ = api.gcode("RESUME")
    mode = api.gcode("TEST_GCODE_MODE")[2]
    finish(api)
    check(what + ": RESUME prints the rest at the right height, with filament",
          fed(moves(n), 100, .4) == [(120, 2.0), (130, 2.0)], fed(moves(n), 100, .4))
    check(what + ": extrusion mode as the file set it (M83)",
          any("relative" in m for m in mode), mode)
    check(what + ": print completes", ok and state(api) == "complete", err or state(api))

def run(args):
    fake = subprocess.Popen(
        [sys.executable, "-u", os.path.join(HERE, "emu_fake_ifs.py"), "--emu", args.emu,
         "--ctl", IFS_CTL, "--link", emu.LINK, "--speed", "40",
         "--log", os.path.join(WORK, "ifs_cmds.log")],
        cwd=args.emu, stdout=open(os.path.join(WORK, "fake_ifs.log"), "w"),
        stderr=subprocess.STDOUT)
    wait_for(lambda: os.path.exists(emu.LINK), 5, .1)
    time.sleep(.5)
    k = emu.Klippy(args)
    try:
        if check("klipper ready with AFC", k.ready, "see %s" % k.log):
            checks(k.api)
    finally:
        k.stop()
        fake.terminate()
        fake.wait()
        print("logs: %s, %s" % (k.log, os.path.join(WORK, "AFC.log")))

def stick(on):
    open(IFS_CTL, "w").write("stick %d\n" % on)
    wait_for(lambda: not os.path.exists(IFS_CTL), 5, .05)
    time.sleep(.3)

def failed_change(api, what):
    """A print whose change from lane4 to lane3 fails in lane4's unload
    (issue #2): paused, and RESUME doesn't go on with lane4."""
    n = start(api, SWAP, "swap.gcode")
    at_part(n)
    check(what + ": printing with lane4", wait_for(
        lambda: afc(api).get("current_load") == "lane4", 5), afc(api).get("current_load"))
    stick(1)
    check(what + ": pauses", wait_for(lambda: state(api) == "paused", 60), state(api))
    time.sleep(1)
    stick(0)
    log = open(os.path.join(WORK, "AFC.log")).read()
    check(what + ": the message names the change",
          "IFS change from lane4 to lane3 failed" in log, log[-300:])
    refused(api, what)
    return n

def refused(api, what):
    n = len(moves())
    ok, err, _ = api.gcode("RESUME")
    time.sleep(2)
    check(what + ": RESUME refused, names lane3", not ok and "lane3" in str(err), (ok, err))
    check(what + ": still paused, no move", state(api) == "paused" and len(moves()) == n,
          (state(api), moves(n)[:3]))

def checks(api):
    api.gcode("SET_KINEMATIC_POSITION X=100 Y=100 Z=10")
    check("PREP: lanes 1-4 Loaded", wait_for(
        lambda: all(lane(api, n).get("status") == "Loaded" for n in range(1, 5)), 60),
        [lane(api, n).get("status") for n in range(1, 5)])
    api.gcode("\n".join("IFS_SET_MATERIAL SLOT=%d TYPE=%s COLOR=%s" % (n, t, c)
                        for n, t, c in ((1, "PLA", "FF0000"), (2, "PETG", "00FF00"),
                                        (3, "ABS", "0000FF"), (4, "TPU", "FFFFFF"))))
    api.gcode("TEST_HEAD_SENSOR PRESENT=1")

    n = start(api, PRINT, "pause.gcode")
    check("pause: printing", at_part(n), state(api))
    api.gcode("PAUSE")
    check("pause: parked over the purge box", state(api) == "paused"
          and moves()[-1][:2] == BOX, (state(api), moves()[-1]))
    resume(api, "plain pause")

    n = start(api, PRINT, "pause.gcode")
    at_part(n)
    api.gcode("PAUSE")
    load(api, "pause + load", 2)
    resume(api, "pause + load")

    n = start(api, PRINT, "pause.gcode")
    at_part(n)
    api.gcode("PAUSE")
    load(api, "pause + 2 loads", 3)
    load(api, "pause + 2 loads", 4)
    resume(api, "pause + 2 loads")

    n = start(api, PRINT, "pause.gcode")
    at_part(n)
    open(IFS_CTL, "w").write("remove 1\n")
    log = os.path.join(WORK, "AFC.log")
    wait_for(lambda: open(log).read().count("waiting for the toolhead sensor"), 20)
    api.gcode("TEST_HEAD_SENSOR PRESENT=0")
    check("runout: pauses", wait_for(lambda: state(api) == "paused", 30), state(api))
    wait_for(lambda: lane(api, 1).get("status") == "None", 20)
    load(api, "runout + load", 3)
    api.gcode("TEST_HEAD_SENSOR PRESENT=1")
    resume(api, "runout + load")
    open(IFS_CTL, "w").write("insert 1\n")
    wait_for(lambda: lane(api, 1).get("status") == "Loaded", 30)

    failed_change(api, "failed change")
    ok, err, _ = api.gcode("CHANGE_TOOL LANE=lane3")
    check("failed change: lane3 loads after", ok and afc(api).get("current_load") == "lane3"
          and ifs(api).get("channel") == 3, err or (afc(api).get("current_load"), ifs(api)))
    check("failed change: still paused", state(api) == "paused", state(api))
    resume(api, "failed change + load")

    # Loaded with Kiln's own command: AFC doesn't see it before RESUME
    failed_change(api, "failed change + Kiln's load")
    ok, err, _ = api.gcode("IFS_LOAD SLOT=3")
    check("failed change + Kiln's load: slot 3 is in", ok and ifs(api).get("channel") == 3,
          err or ifs(api).get("channel"))
    resume(api, "failed change + Kiln's load")
    check("failed change + Kiln's load: AFC has lane3 after", wait_for(
        lambda: afc(api).get("current_load") == "lane3", 10), afc(api).get("current_load"))

    # The user takes another lane for the rest: only on their word
    failed_change(api, "other lane")
    api.gcode("CHANGE_TOOL LANE=lane2")
    refused(api, "other lane")
    n = len(moves())
    ok, err, _ = api.gcode("RESUME FORCE=1")
    finish(api)
    check("other lane: RESUME FORCE=1 prints the rest",
          ok and state(api) == "complete" and fed(moves(n), 100, .4) == [(120, 2.0), (130, 2.0)],
          (err, state(api), fed(moves(n), 100, .4)))

    # Or gives the print's tool to another lane
    failed_change(api, "tool on another lane")
    ok, err, _ = api.gcode("SET_MAP LANE=lane1 MAP=T2\nCHANGE_TOOL LANE=lane1")
    check("tool on another lane: loads", ok and afc(api).get("current_load") == "lane1",
          err or afc(api).get("current_load"))
    resume(api, "tool on another lane")
    api.gcode("SET_MAP LANE=lane3 MAP=T2")

    failed_change(api, "failed change + cancel")
    api.gcode("CANCEL_PRINT")
    wait_for(lambda: state(api) in ("cancelled", "standby"), 30)
    time.sleep(2)
    n = start(api, PRINT.replace("T0\n", ""), "pause.gcode")
    at_part(n)
    api.gcode("PAUSE")
    resume(api, "print after a failed change + cancel")

    n = start(api, PRINT, "pause.gcode")
    at_part(n)
    api.gcode("PAUSE")
    load(api, "cancel", 3)
    api.gcode("CANCEL_PRINT")
    wait_for(lambda: state(api) in ("cancelled", "standby"), 30)
    time.sleep(2)
    n = start(api, NEXT, "next.gcode")
    finish(api)
    mv = moves(n)
    check("next print after a cancel: completes", state(api) == "complete", state(api))
    check("next print after a cancel: right place after its own tool change",
          fed(mv, 50, 20) == [(60, 2.0), (70, 2.0)], fed(mv, 50, 20))
    check("next print after a cancel: never back at the old print",
          not [m for m in mv if m[2] < 1 and m[1] == 100], [m for m in mv if m[2] < 1][:3])

if __name__ == "__main__":
    emu.TEST_CFG += CFG + open(os.path.join(HERE, "kiln_files", "pause.cfg")).read() + "\n"
    emu.MORE_LINKS["emu_moves.py"] = os.path.join(HERE, "emu_moves.py")
    emu.run = run
    emu.main()
