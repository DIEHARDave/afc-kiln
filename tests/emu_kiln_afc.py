"""KILN_AFC against Kiln's ifs.py and a simulated IFS, in Klipper batch mode.

Runs Klipper (Kiln's pinned version, linux-process MCU dictionary, no
hardware) with Kiln's ifs.py (tests/kiln_files, copied from a printer),
the plugin's bootstrap and AFC_IFS unit, the real AFC-Klipper-Add-On, a
fake IFS on a pty (KILN_IFSJacker's fake_ifs.py) and a Moonraker stub, and
drives AFC's commands through kiln_test_probe.py.

    python3 tests/emu_kiln_afc.py --klipper ~/kiln-klipper \\
        --afc /mnt/d/Dev/3D-Printing/AFC-Klipper-Add-On \\
        --emu /mnt/d/Dev/3D-Printing/KILN_IFSJacker/emulator \\
        --python ~/klippy-test-env/bin/python

With --kiln <kiln-os checkout> Kiln's own plugin manager loads the plugin.

Linux only (ptys, FIFOs).
"""
import argparse
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.realpath(__file__))
PLUGIN = os.path.dirname(HERE)
# Another folder and port (and --klipper) let runs go side by side
WORK = os.path.expanduser(os.environ.get("KILN_EMU_WORK", "~/kiln_afc_test"))
LINK = os.path.join(WORK, "ifs")
MOONRAKER_PORT = int(os.environ.get("KILN_EMU_PORT", "7139"))
# Lines `remove <slot>` / `insert <slot>` for the fake IFS (emu_fake_ifs.py)
IFS_CTL = os.path.join(WORK, "ifs_ctl")
# afc_kiln's afclite spool hand-over (AFC_IFS SEED_SUFFIX next to AFC.var)
SEED_FILE = os.path.join(WORK, "AFC", "AFC.var.afclite-spools.json")

results = []

def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name,
                        "  (%s)" % (detail,) if detail else ""), flush=True)
    return ok

# -- Moonraker stub: what AFC asks for ---------------------------------------

# Spoolman behind Moonraker's proxy; spool 9 is used up (AFC refuses it)
SPOOLS = {n: {'id': n, 'remaining_weight': w, 'initial_weight': 1000, 'spool_weight': 190,
              'filament': {'name': 'Test %d' % n, 'material': 'PLA', 'color_hex': c,
                           'density': 1.24, 'diameter': 1.75,
                           'vendor': {'name': 'Test'}}}
          for n, w, c in ((5, 800.0, '112233'), (6, 600.0, '445566'), (9, 0.0, '778899'))}

class MoonrakerStub(http.server.BaseHTTPRequestHandler):
    db = {}
    def log_message(self, *a):
        pass
    def _send(self, result):
        body = json.dumps({'result': result}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        p = self.path
        if p.startswith('/server/info'):
            return self._send({'klippy_state': 'ready'})
        if p.startswith('/server/config'):
            return self._send({'orig': {'spoolman': {'server': 'http://127.0.0.1:1'}},
                               'config': {}})
        if p.startswith('/server/database/item'):
            return self._send({'value': {}})
        if p.startswith('/server/files/metadata'):
            return self._send({})
        self._send({})
    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n)
        if self.path.startswith('/server/spoolman/proxy'):
            q = urllib.parse.parse_qs(body.decode())
            path = q.get('path', ['/v1/spool/0'])[0]
            if path == '/v1/info':
                return self._send({'version': '0.22.1'})
            sid = int(path.rsplit('/', 1)[1])
            if sid not in SPOOLS:
                self.send_response(404)
                self.end_headers()
                return
            return self._send(SPOOLS[sid])
        try:
            item = json.loads(body)
            if item.get('namespace') == 'lane_data':
                MoonrakerStub.db[item['key']] = item['value']
        except ValueError:
            pass
        self._send({})
    def do_DELETE(self):
        self._send({})

def start_moonraker():
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', MOONRAKER_PORT), MoonrakerStub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

# -- Klipper in batch mode, driven through kiln_test_probe.py ---------------

class Api:
    def __init__(self, writer):
        self.writer = writer
        self.next_id = 0
        self.results = os.path.join(WORK, "results.jsonl")
        self.status = os.path.join(WORK, "status.json")
    def _result(self, rid, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if os.path.exists(self.results):
                for line in open(self.results).read().splitlines():
                    r = json.loads(line)
                    if r['id'] == rid:
                        return r
            time.sleep(.05)
        raise TimeoutError("no result for TEST_RUN %s" % (rid,))
    def gcode(self, script, timeout=180.):
        out = []
        for line in [l for l in script.split("\n") if l.strip()]:
            self.next_id += 1
            rid = str(self.next_id)
            os.write(self.writer, ('TEST_RUN ID=%s CMD="%s"\n' % (
                rid, line.replace('"', "'"))).encode())
            r = self._result(rid, timeout)
            out += r['output']
            if not r['ok']:
                return False, r['error'], out
        time.sleep(.3)
        return True, "", out
    def query(self, *objects):
        for i in range(40):
            try:
                st = json.load(open(self.status))['status']
                break
            except (OSError, ValueError):
                time.sleep(.05)
        else:
            st = {}
        return {o: st.get(o) for o in objects}

LANES = ["AFC_lane lane%d" % i for i in range(1, 5)]
PROBE_OBJECTS = ", ".join(["ifs", "ifs_materials", "AFC", "AFC_IFS IFS", "print_stats",
                           "spoolman_slots", "virtual_sdcard",
                           "AFC_extruder extruder"] + LANES)

TEST_CFG = """
[filament_switch_sensor toolhead]
switch_pin: gpio20
pause_on_runout: True

[spoolman_slots]

[emu_head_sensor]
"""

# More Klipper test modules (name: file) and the checks to run, for
# emu_kiln_pause.py
MORE_LINKS = {}

def plugin_cfg(args):
    # The two files Kiln includes on an AD5X, in its order
    text = "\n".join(open(os.path.join(PLUGIN, fn)).read()
                     for fn in ("plugin.cfg", "printers/ifs.cfg"))
    text = text.replace("/home/klipper/printer_data/config/AFC",
                        os.path.join(WORK, "AFC"))
    text = text.replace("[afc_kiln]\n", "[afc_kiln]\nafc_path: %s\n" % args.afc)
    text = text.replace("force_assign_map: True\n",
                        "force_assign_map: True\nmoonraker_port: %d\n"
                        "moonraker_host: http://127.0.0.1\n" % MOONRAKER_PORT)
    text = text.replace("extruder: extruder\n",
                        "extruder: extruder\nhead_sensor: filament_switch_sensor toolhead\n", 1)
    return text

def managed_cfg(args):
    """The plugin loaded by Kiln's own plugin manager (--kiln): enabled in
    plugins.cfg, its files included by plugins-active.cfg, the test's options
    in sections after it as in an owner's local.cfg."""
    user = os.path.join(WORK, "plugins")
    mine = os.path.join(user, "afc")
    os.makedirs(mine)
    # Copies: Kiln takes no module folder that is a link out of the plugin
    for name in ("printers", "extras", "afc_ifs"):
        shutil.copytree(os.path.join(PLUGIN, name), os.path.join(mine, name),
                        ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("plugin.json", "plugin.cfg", "AFC_COMMIT"):
        shutil.copy(os.path.join(PLUGIN, name), mine)
    args.afc = shutil.copytree(
        args.afc, os.path.join(mine, "AFC-Klipper-Add-On"),
        ignore=shutil.ignore_patterns(".git", "__pycache__", "tests"))
    plugins = os.path.join(WORK, "plugins.cfg")
    with open(plugins, "w") as f:
        f.write("[include %s/plugi[n].cfg]\n" % mine)
    none = os.path.join(WORK, "none")
    sys.path.insert(0, os.path.join(args.kiln, "klipper", "common", "extras"))
    import ad5x_plugins
    # What Kiln's Klipper does before it reads its config
    active, skipped, _, text = ad5x_plugins.write_active(
        plugins, none, user, catalog_file=none, ifs_flag=none,
        device=ad5x_plugins.read_device(none, none, none))
    check("Kiln's plugin manager takes the plugin on an AD5X",
          list(active) == ["afc"] and not skipped, (active, skipped))
    check("and includes the AD5X part after plugin.cfg",
          "/afc/plugi[n].cfg]\n[include %s/printers/ifs.cfg]" % mine in text, text)
    return """
[ad5x_plugins]
plugins_file: %(plugins)s
moonraker_file: %(work)s/moonraker-plugins.conf
user_dir: %(user)s
shipped_dir: %(none)s
staging_dir: %(work)s/staging
catalog_file: %(none)s
moonraker_restart_file: %(work)s/restart-moonraker
ifs_mcu_dir: %(none)s
ifs_klipper_flag: %(none)s
generic_ifs_cfg: %(none)s
factory_cfg: %(none)s
plugins_root_dir: %(none)s
agent_dir: %(none)s
host_file: %(none)s
device_file: %(none)s
device_features_file: %(none)s
features_file: %(none)s
[include %(work)s/plugins-active.cfg]

[afc_kiln]
afc_path: %(afc)s
[AFC]
VarFile: %(work)s/AFC/AFC.var
moonraker_port: %(port)d
moonraker_host: http://127.0.0.1
[AFC_IFS IFS]
head_sensor: filament_switch_sensor toolhead
""" % {"plugins": plugins, "work": WORK, "user": user, "none": none,
       "afc": args.afc, "port": MOONRAKER_PORT}

class Klippy:
    def __init__(self, args):
        base = open(os.path.join(args.emu, "klipper_test", "printer.cfg")).read()
        base = base.replace("channels: auto\n", "").replace("/tmp/kiln_ifs_test", WORK).replace("/tmp/ifs\n", LINK + "\n")
        cfg = base + TEST_CFG + (managed_cfg if args.kiln else plugin_cfg)(args)
        cfg += "\n[kiln_test_probe]\ndir: %s\nobjects: %s\n" % (WORK, PROBE_OBJECTS)
        self.cfg = os.path.join(WORK, "printer.cfg")
        open(self.cfg, "w").write(cfg)
        self.fifo = os.path.join(WORK, "input.fifo")
        os.mkfifo(self.fifo)
        self.log = os.path.join(WORK, "klippy.log")
        k = os.path.expanduser(args.klipper)
        self.writer = os.open(self.fifo, os.O_RDWR)
        self.proc = subprocess.Popen(
            [args.python, os.path.join(k, "klippy", "klippy.py"), self.cfg,
             "-i", self.fifo, "-o", os.path.join(WORK, "out.serial"),
             "-d", os.path.join(k, "out", "klipper.dict"), "-l", self.log],
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        self.api = Api(self.writer)
        status = os.path.join(WORK, "status.json")
        for i in range(200):
            if os.path.exists(status) or self.proc.poll() is not None:
                break
            time.sleep(.1)
        self.ready = os.path.exists(status)
    def stop(self):
        try:
            os.close(self.writer)
        except OSError:
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()

def wait_for(fn, timeout, step=.25):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()

def lane(api, n):
    return api.query("AFC_lane lane%d" % n)["AFC_lane lane%d" % n] or {}

def ifs(api):
    return api.query("ifs")["ifs"] or {}

# AFC's status: current_load is the lane in the toolhead, current_lane the
# lane a load is under way for
def afc(api):
    return api.query("AFC")["AFC"] or {}

def run(args):
    emu = subprocess.Popen(
        [sys.executable, "-u", os.path.join(HERE, "emu_fake_ifs.py"), "--emu", args.emu,
         "--ctl", IFS_CTL, "--link", LINK, "--speed", "40",
         "--log", os.path.join(WORK, "ifs_cmds.log")],
        cwd=args.emu, stdout=open(os.path.join(WORK, "fake_ifs.log"), "w"),
        stderr=subprocess.STDOUT)
    for i in range(50):
        if os.path.exists(LINK):
            break
        time.sleep(.1)
    time.sleep(.5)
    k = Klippy(args)
    api = k.api
    try:
        if not check("klipper ready with AFC + AFC_IFS", k.ready,
                     "see %s" % k.log):
            return
        st = api.query("AFC")["AFC"]
        check("AFC object exists", st is not None and '_error' not in st,
              st and st.get('_error'))
        api.gcode("SET_KINEMATIC_POSITION X=100 Y=100 Z=10")
        wait_for(lambda: ifs(api).get('connected'), 15)
        # PREP runs 2 s after ready and waits for Moonraker
        prepped = wait_for(lambda: all(lane(api, n).get('status') == 'Loaded'
                                       for n in range(1, 5)), 60)
        check("PREP: lanes 1-4 Loaded from ifs.loaded_channels", prepped,
              [lane(api, n).get('status') for n in range(1, 5)])
        check("lane maps T0-T3", [lane(api, n).get('map') for n in range(1, 5)]
              == [["T0"], ["T1"], ["T2"], ["T3"]],
              [lane(api, n).get('map') for n in range(1, 5)])

        # AFC DEV keys lane_data by T(n), one record per mapped tool
        check("PREP: lane_data written for T0-T3",
              wait_for(lambda: sorted(MoonrakerStub.db) == ["T0", "T1", "T2", "T3"], 10),
              sorted(MoonrakerStub.db))

        def kslot(n):
            return (api.query("ifs_materials")["ifs_materials"] or {}).get('slots', {}).get(str(n), {})
        ok, err, out = api.gcode("IFS_SET_MATERIAL SLOT=2 TYPE=PETG COLOR=FF0000")
        got = wait_for(lambda: (lane(api, 2).get('material'), lane(api, 2).get('color'))
                       == ('PETG', '#FF0000'), 10)
        check("Kiln -> AFC: IFS_SET_MATERIAL shows on lane2", ok and got,
              err or (lane(api, 2).get('material'), lane(api, 2).get('color')))
        check("Kiln -> AFC: lane_data T1 (lane2) updated",
              wait_for(lambda: MoonrakerStub.db.get('T1', {}).get('material') == 'PETG', 10),
              MoonrakerStub.db.get('T1'))
        ok, err, out = api.gcode("SET_COLOR LANE=lane3 COLOR=00FF00\n"
                                 "SET_MATERIAL LANE=lane3 MATERIAL=ABS")
        got = wait_for(lambda: (kslot(3).get('type'), kslot(3).get('color')) == ('ABS', '#00FF00'), 10)
        check("AFC -> Kiln: SET_COLOR/SET_MATERIAL reach ifs_materials slot 3", ok and got,
              err or kslot(3))

        # Spools: AFC lanes <-> Kiln's spoolman plugin
        def kspool(n):
            return ((api.query("spoolman_slots")["spoolman_slots"] or {})
                    .get('slots', {}).get(str(n)))
        # main() left the seed afc_kiln writes when it replaces afclite
        got = wait_for(lambda: lane(api, 4).get('spool_id') == 6 and kspool(4) == 6, 20)
        check("after afclite: its lane spool (slot 4 = 6) is kept, both sides", got,
              (lane(api, 4).get('spool_id'), kspool(4)))
        check("after afclite: the seed file is used once",
              not os.path.exists(SEED_FILE))
        api.gcode("SET_SPOOL_ID LANE=lane4 SPOOL_ID=")
        wait_for(lambda: lane(api, 4).get('spool_id') is None and kspool(4) is None, 15)
        ok, err, out = api.gcode("SET_SPOOL_ID LANE=lane2 SPOOL_ID=5")
        got = wait_for(lambda: lane(api, 2).get('spool_id') == 5 and kspool(2) == 5, 15)
        check("AFC -> Kiln: SET_SPOOL_ID lane2 reaches spoolman_slots slot 2", ok and got,
              err or (lane(api, 2).get('spool_id'), kspool(2)))
        ok, err, out = api.gcode("SPOOLMAN_SET_SLOT SLOT=3 SPOOL=6")
        got = wait_for(lambda: lane(api, 3).get('spool_id') == 6, 15)
        check("Kiln -> AFC: SPOOLMAN_SET_SLOT slot 3 shows on lane3", ok and got,
              err or lane(api, 3).get('spool_id'))
        ok, err, out = api.gcode("SPOOLMAN_SET_SLOT SLOT=4 SPOOL=5")
        got = wait_for(lambda: (lane(api, 4).get('spool_id'), lane(api, 2).get('spool_id'),
                                kspool(2)) == (5, None, None), 15)
        check("Kiln -> AFC: a spool set on slot 4 moves off lane2 (both sides)", ok and got,
              err or (lane(api, 4).get('spool_id'), lane(api, 2).get('spool_id'), kspool(2)))
        ok, err, out = api.gcode("SPOOLMAN_SET_SLOT SLOT=1 SPOOL=9")
        time.sleep(3)
        got = wait_for(lambda: kspool(1) is None and lane(api, 1).get('spool_id') is None, 20)
        check("an empty spool AFC refuses: slot 1 follows AFC back to none", ok and got,
              err or (lane(api, 1).get('spool_id'), kspool(1)))
        api.gcode("SET_SPOOL_ID LANE=lane3 SPOOL_ID=\nSET_SPOOL_ID LANE=lane4 SPOOL_ID=")
        got = wait_for(lambda: [kspool(n) for n in (1, 2, 3, 4)] == [None] * 4, 15)
        check("clearing AFC's spools clears spoolman_slots", got,
              [kspool(n) for n in (1, 2, 3, 4)])

        ok, err, out = api.gcode("T1")
        check("T1 loads lane2 through IFS_LOAD", ok and ifs(api).get('channel') == 2,
              err or ifs(api).get('channel'))
        check("AFC: lane2 in the toolhead", afc(api).get('current_load') == 'lane2'
              and lane(api, 2).get('tool_loaded'),
              (afc(api).get('current_load'), lane(api, 2).get('status')))

        ok, err, out = api.gcode("T2")
        check("T2 (idle): unload lane2, load lane3", ok and ifs(api).get('channel') == 3,
              err or ifs(api).get('channel'))
        check("AFC: lane3 current, lane2 back to Loaded",
              afc(api).get('current_load') == 'lane3' and lane(api, 2).get('status') == 'Loaded',
              (afc(api).get('current_load'), lane(api, 2).get('status')))

        ok, err, out = api.gcode("TOOL_UNLOAD")
        check("TOOL_UNLOAD empties the toolhead", ok and ifs(api).get('channel') == 0,
              err or ifs(api).get('channel'))
        check("AFC: nothing current", afc(api).get('current_load') is None,
              afc(api).get('current_load'))

        # Kiln's tool map (IFS_MAP_TOOL, a print's color matching) routes T<n>
        ok, err, out = api.gcode("IFS_MAP_TOOL TOOL=1 SLOT=4")
        time.sleep(3)
        ok2, err2, out = api.gcode("T1")
        check("T1 follows Kiln's tool map (tool 1 -> slot 4)",
              ok and ok2 and ifs(api).get('channel') == 4
              and afc(api).get('current_load') == 'lane4',
              err or err2 or (ifs(api).get('channel'), afc(api).get('current_load')))
        api.gcode("IFS_MAP_TOOL RESET=1")
        time.sleep(3)
        ok, err, out = api.gcode("T1")
        check("T1 back on lane2 after IFS_MAP_TOOL RESET",
              ok and ifs(api).get('channel') == 2, err or ifs(api).get('channel'))
        check("lane maps back to T0-T3 after RESET",
              [lane(api, n).get('map') for n in (1, 2, 3, 4)] == [["T0"], ["T1"], ["T2"], ["T3"]],
              [lane(api, n).get('map') for n in (1, 2, 3, 4)])
        api.gcode("TOOL_UNLOAD")

        ok, err, out = api.gcode("IFS_LOAD SLOT=4")
        mirrored = wait_for(lambda: afc(api).get('current_load') == 'lane4', 10)
        check("IFS_LOAD by hand is mirrored into AFC (lane4)", ok and mirrored,
              err or afc(api).get('current_load'))
        ok, err, out = api.gcode("IFS_UNLOAD")
        cleared = wait_for(lambda: afc(api).get('current_load') is None, 10)
        check("IFS_UNLOAD by hand is mirrored (nothing current)", ok and cleared,
              err or afc(api).get('current_load'))

        ok, err, out = api.gcode("LANE_UNLOAD LANE=lane1")
        empty = wait_for(lambda: 1 not in (ifs(api).get('loaded_channels') or [1]), 15)
        check("LANE_UNLOAD (eject) lane1 through IFS_EJECT", ok and empty,
              err or ifs(api).get('loaded_channels'))
        gone = wait_for(lambda: lane(api, 1).get('status') == 'None', 15)
        check("AFC: lane1 empty after eject", gone, lane(api, 1).get('status'))

        # A print with tool changes: the first load is IFS_LOAD, each change
        # one IFS_SWAP (AFC_IFS folds the unload into it)
        open(os.path.join(WORK, "gcodes", "swap.gcode"), "w").write(
            "G90\nT1\nG1 X20 Y20 F6000\nT2\nG1 X30 Y30\nT3\nG1 X40 Y40\n")
        afc_log = os.path.join(WORK, "AFC.log")
        mark = os.path.getsize(afc_log)
        ok, err, out = api.gcode("SDCARD_PRINT_FILE FILENAME=swap.gcode")
        done = wait_for(lambda: api.query("print_stats")["print_stats"]["state"]
                        in ("complete", "error", "cancelled"), 240, step=.5)
        state = api.query("print_stats")["print_stats"]
        check("print with T1, T2, T3 completes", ok and done
              and state["state"] == "complete", err or state)
        cmds = [l.split("AFC_IFS: ", 1)[1].strip() for l in
                open(afc_log).read()[mark:].splitlines() if "AFC_IFS: IFS_" in l]
        check("print: IFS_LOAD then one IFS_SWAP per change", cmds ==
              ["IFS_LOAD SLOT=2", "IFS_SWAP CHANNEL=3", "IFS_SWAP CHANNEL=4"], cmds)
        check("print: lane4 in the toolhead at the end",
              ifs(api).get('channel') == 4 and afc(api).get('current_load') == 'lane4',
              (ifs(api).get('channel'), afc(api).get('current_load')))
        check("print: lane2 and lane3 back to Loaded",
              [lane(api, n).get('status') for n in (2, 3)] == ['Loaded', 'Loaded'],
              [lane(api, n).get('status') for n in (2, 3)])

        # Eject an idle lane during a print: AFC refuses LANE_UNLOAD while
        # printing; AFC_IFS runs Kiln's eject beside the print instead
        lines = ["G90", "T1"]
        for i in range(120):
            lines += ["TEST_SLEEP S=0.25", "G1 X%d Y20 F6000" % (20 + i % 50)]
        open(os.path.join(WORK, "gcodes", "eject.gcode"), "w").write(
            "".join(line + chr(10) for line in lines))
        ok, err, out = api.gcode("SDCARD_PRINT_FILE FILENAME=eject.gcode")
        loaded = wait_for(lambda: ifs(api).get('channel') == 2
                          and afc(api).get('current_load') == 'lane2', 120)
        check("eject print: T1 loads lane2", ok and loaded,
              err or (ifs(api).get('channel'), afc(api).get('current_load')))
        mark = os.path.getsize(afc_log)
        ok, err, out = api.gcode("LANE_UNLOAD LANE=lane2")
        refused = "Cannot eject lane while printer is printing" in open(afc_log).read()[mark:]
        check("eject print: the lane in the toolhead is still refused (AFC's message)",
              lane(api, 2).get('tool_loaded') and ifs(api).get('channel') == 2 and refused,
              (err, refused, ifs(api).get('channel')))
        pos0 = api.query("virtual_sdcard")["virtual_sdcard"]["file_position"]
        t0 = time.time()
        ok, err, out = api.gcode("LANE_UNLOAD LANE=lane3")
        t1 = time.time()
        pos1 = api.query("virtual_sdcard")["virtual_sdcard"]["file_position"]
        check("eject print: LANE_UNLOAD lane3 returns at once", ok and t1 - t0 < 3
              and any("beside the print" in o for o in out),
              err or ("%.1f s" % (t1 - t0), out))
        busy = wait_for(lambda: ifs(api).get('operation') == 'eject', 5, step=.1)
        empty = wait_for(lambda: 3 not in (ifs(api).get('loaded_channels') or [3]), 60, step=.2)
        t2 = time.time()
        pos2 = api.query("virtual_sdcard")["virtual_sdcard"]["file_position"]
        state = api.query("print_stats")["print_stats"]["state"]
        check("eject print: slot 3 ejected through Kiln's eject", busy and empty,
              (busy, ifs(api).get('loaded_channels')))
        check("eject print: the print kept going during the eject",
              pos2 > pos1 >= pos0 and state == 'printing',
              (pos0, pos1, pos2, state, "%.1f s" % (t2 - t1)))
        check("eject print: lane3 empty, lane2 still in the toolhead",
              wait_for(lambda: lane(api, 3).get('status') == 'None', 10)
              and afc(api).get('current_load') == 'lane2',
              (lane(api, 3).get('status'), afc(api).get('current_load')))
        done = wait_for(lambda: api.query("print_stats")["print_stats"]["state"]
                        in ("complete", "error", "cancelled"), 240, step=.5)
        state = api.query("print_stats")["print_stats"]
        check("eject print completes", done and state["state"] == "complete", state)

        # Runout with a backup lane: lane2's slot runs empty in a print. The IFS
        # can't pull back a tail that left its slot, so the change waits for
        # the strand's end at the toolhead sensor, then swaps to lane4 once,
        # with no eject of the empty slot
        api.gcode("SET_RUNOUT LANE=lane2 RUNOUT=lane4\nTEST_HEAD_SENSOR PRESENT=1")
        lines = ["G90", "T1"]
        for i in range(160):
            lines += ["TEST_SLEEP S=0.25", "G1 X%d Y30 F6000" % (20 + i % 50)]
        open(os.path.join(WORK, "gcodes", "runout.gcode"), "w").write(
            "".join(line + chr(10) for line in lines))
        ok, err, out = api.gcode("SDCARD_PRINT_FILE FILENAME=runout.gcode")
        check("runout print: lane2 in the toolhead",
              ok and wait_for(lambda: afc(api).get('current_load') == 'lane2'
                              and api.query("print_stats")["print_stats"]["state"]
                              == 'printing', 30),
              err or (afc(api).get('current_load'), ifs(api).get('channel')))
        mark = os.path.getsize(afc_log)
        open(IFS_CTL, "w").write("remove 2\n")
        waiting = wait_for(lambda: "waiting for the toolhead sensor"
                           in open(afc_log).read()[mark:], 20)
        time.sleep(2)
        state = api.query("print_stats")["print_stats"]["state"]
        check("runout print: slot 2 empty, the print goes on (strand still in the head)",
              waiting and state == 'printing' and ifs(api).get('channel') == 2
              and afc(api).get('current_load') == 'lane2',
              (waiting, state, ifs(api).get('channel'), afc(api).get('current_load')))
        api.gcode("TEST_HEAD_SENSOR PRESENT=0")
        swapping = wait_for(lambda: ifs(api).get('operation') == 'swap', 30, step=.1)
        api.gcode("TEST_HEAD_SENSOR PRESENT=1")
        changed = wait_for(lambda: afc(api).get('current_load') == 'lane4'
                           and api.query("print_stats")["print_stats"]["state"]
                           == 'printing', 60)
        check("runout print: the strand's end at the head changes to lane4 and resumes",
              swapping and changed,
              (swapping, afc(api).get('current_load'), ifs(api).get('channel'),
               api.query("print_stats")["print_stats"]["state"]))
        cmds = [l.split("AFC_IFS: ", 1)[1].strip() for l in
                open(afc_log).read()[mark:].splitlines() if "AFC_IFS: IFS_" in l]
        check("runout print: one IFS_SWAP, no eject of the empty slot",
              cmds == ["IFS_SWAP CHANNEL=4"], cmds)
        check("runout print: T1 moved to lane4 (AFC and Kiln's tool map), lane2 empty",
              "T1" in (lane(api, 4).get('map') or [])
              and str((ifs(api).get('tool_map') or {}).get('1')) == '4'
              and lane(api, 2).get('status') == 'None',
              (lane(api, 4).get('map'), ifs(api).get('tool_map'), lane(api, 2).get('status')))
        done = wait_for(lambda: api.query("print_stats")["print_stats"]["state"]
                        in ("complete", "error", "cancelled"), 240, step=.5)
        state = api.query("print_stats")["print_stats"]
        check("runout print completes", done and state["state"] == "complete", state)

        # auto_runout: no runout lane set, the backup is the loaded slot with the
        # same filament (Kiln's refill_backups); Kiln's own refill stays out
        api.gcode("SET_RUNOUT LANE=lane4 RUNOUT=NONE\nSET_RUNOUT LANE=lane2 RUNOUT=NONE")
        open(IFS_CTL, "w").write("insert 2\n")
        back = wait_for(lambda: lane(api, 2).get('status') == 'Loaded', 30)
        api.gcode("IFS_SET_MATERIAL SLOT=2 TYPE=PLA COLOR=123456\n"
                  "IFS_SET_MATERIAL SLOT=4 TYPE=PLA COLOR=123456\n"
                  "IFS_AUTO_REFILL ENABLE=1 MATCH=exact")
        backups = wait_for(lambda: 2 in ((ifs(api).get('refill_backups') or {}).get('4') or []), 10)
        check("auto runout: lane2 back and Kiln lists slot 2 as slot 4's backup",
              back and backups, (lane(api, 2).get('status'), ifs(api).get('refill_backups')))
        lines = ["G90"]
        for i in range(160):
            lines += ["TEST_SLEEP S=0.25", "G1 X%d Y40 F6000" % (20 + i % 50)]
        open(os.path.join(WORK, "gcodes", "auto.gcode"), "w").write(
            "".join(line + chr(10) for line in lines))
        ok, err, out = api.gcode("SDCARD_PRINT_FILE FILENAME=auto.gcode")
        wait_for(lambda: api.query("print_stats")["print_stats"]["state"] == 'printing', 20)
        mark = os.path.getsize(afc_log)
        open(IFS_CTL, "w").write("remove 4\n")
        waiting = wait_for(lambda: "waiting for the toolhead sensor"
                           in open(afc_log).read()[mark:], 20)
        time.sleep(3)
        check("auto runout: slot 4 empty, the print goes on, Kiln's refill did not swap",
              waiting and api.query("print_stats")["print_stats"]["state"] == 'printing'
              and ifs(api).get('channel') == 4 and not ifs(api).get('refill'),
              (waiting, api.query("print_stats")["print_stats"]["state"],
               ifs(api).get('channel'), ifs(api).get('refill')))
        api.gcode("TEST_HEAD_SENSOR PRESENT=0")
        swapping = wait_for(lambda: ifs(api).get('operation') == 'swap', 30, step=.1)
        api.gcode("TEST_HEAD_SENSOR PRESENT=1")
        changed = wait_for(lambda: afc(api).get('current_load') == 'lane2'
                           and api.query("print_stats")["print_stats"]["state"]
                           == 'printing', 60)
        cmds = [l.split("AFC_IFS: ", 1)[1].strip() for l in
                open(afc_log).read()[mark:].splitlines() if "AFC_IFS: IFS_" in l]
        check("auto runout: changes to the matching lane2 with one IFS_SWAP",
              swapping and changed and cmds == ["IFS_SWAP CHANNEL=2"],
              (swapping, afc(api).get('current_load'), cmds))
        check("auto runout: lane4's runout setting left unset",
              lane(api, 4).get('runout_lane') in (None, 'NONE', ''),
              lane(api, 4).get('runout_lane'))
        done = wait_for(lambda: api.query("print_stats")["print_stats"]["state"]
                        in ("complete", "error", "cancelled"), 240, step=.5)
        state = api.query("print_stats")["print_stats"]
        check("auto runout print completes", done and state["state"] == "complete", state)
    finally:
        k.stop()
        emu.terminate()
        emu.wait()
        afc_log = os.path.join(WORK, "AFC.log")
        print("logs: %s, %s" % (k.log, afc_log))

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--klipper", required=True)
    ap.add_argument("--afc", required=True, help="AFC-Klipper-Add-On checkout")
    ap.add_argument("--emu", required=True, help="KILN_IFSJacker emulator dir")
    ap.add_argument("--kiln", help="kiln-os checkout (v1.3.0 or later): its plugin "
                    "manager loads the plugin, as on a printer")
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args()
    args.afc = os.path.expanduser(args.afc)
    args.emu = os.path.expanduser(args.emu)
    args.kiln = args.kiln and os.path.expanduser(args.kiln)
    extras = os.path.join(os.path.expanduser(args.klipper), "klippy", "extras")
    links = {"ifs.py": os.path.join(HERE, "kiln_files", "ifs.py"),
             "kiln_test_probe.py": os.path.join(args.emu, "klipper_test", "kiln_test_probe.py"),
             "afc_kiln.py": os.path.join(PLUGIN, "extras", "afc_kiln.py"),
             "afc_kiln_ifs.py": os.path.join(PLUGIN, "extras", "afc_kiln_ifs.py"),
             "spoolman_slots.py": os.path.join(HERE, "kiln_files", "spoolman_slots.py"),
             "emu_head_sensor.py": os.path.join(HERE, "emu_head_sensor.py")}
    if args.kiln:
        # Kiln finds the plugin's own modules
        del links["afc_kiln.py"], links["afc_kiln_ifs.py"]
        links["ad5x_plugins.py"] = os.path.join(
            args.kiln, "klipper", "common", "extras", "ad5x_plugins.py")
    links.update(MORE_LINKS)
    for name, target in links.items():
        path = os.path.join(extras, name)
        if os.path.lexists(path):
            os.unlink(path)
        os.symlink(target, path)
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(os.path.join(WORK, "gcodes"))
    os.makedirs(os.path.join(WORK, "AFC"))
    open(os.path.join(WORK, "variables.cfg"), "w").close()
    with open(SEED_FILE, "w") as f:
        json.dump({"slots": {"4": 6}}, f)
    if os.path.lexists(LINK):
        os.unlink(LINK)
    start_moonraker()
    try:
        run(args)
    finally:
        for name in links:
            os.unlink(os.path.join(extras, name))
    failed = [r for r in results if not r[1]]
    print("\n%d checks, %d failed" % (len(results), len(failed)))
    sys.exit(1 if failed else 0)

if __name__ == "__main__":
    main()
