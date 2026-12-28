#!/usr/bin/env python3
"""The plugin on Kiln OS's Snapmaker U1 in kiln-sim: Snapmaker's Klipper with
Kiln's U1 config on five emulated boards (kiln-sim server/native/u1run.sh).

usage: emu_kiln_u1.py RUN_DIR CONTROL_PORT SCENARIO
Not tested here: Kiln's own Moonraker, screens and Spoolman.

RUN_DIR has klippy.sock of a printer that just started with the plugin on;
CONTROL_PORT is its --control-port (the lanes' filament). $U1_RESTART is a
command that turns that printer off and on (u1stop.sh, u1run.sh). Each scenario wants
a fresh start; run one per printer.
"""
import json, os, socket, subprocess, sys, time, urllib.request

HEADS = range(4)
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("%s %s%s" % ("PASS" if ok else "FAIL", name,
                       "" if ok else "  <- %s" % (detail,)), flush=True)
    return ok


class Api:
    """klippy's API socket: G-code, status, and Moonraker's remote method
    that AFC calls for the active spool"""
    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(path)
        self.buf, self.ids, self.out, self.done = b'', 0, [], {}
        self.call('gcode/subscribe_output', {'response_template': {'o': 1}})
        self.call('register_remote_method',
                  {'remote_method': 'spoolman_set_active_spool',
                   'response_template': {'spool': 1}})

    def pump(self, timeout):
        self.sock.settimeout(timeout)
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return
        if not data:
            raise EOFError("klippy closed its socket")
        self.buf += data
        while b'\x03' in self.buf:
            raw, self.buf = self.buf.split(b'\x03', 1)
            msg = json.loads(raw)
            if 'o' in msg:
                self.out.append(msg['params']['response'])
            elif 'id' in msg:
                self.done[msg['id']] = msg

    def send(self, method, params=None):
        self.ids += 1
        self.sock.sendall(json.dumps({'id': self.ids, 'method': method,
                                      'params': params or {}}).encode() + b'\x03')
        return self.ids

    def wait(self, rid, timeout):
        end = time.time() + timeout
        while rid not in self.done:
            if time.time() > end:
                raise TimeoutError("no answer in %ds; last output: %s"
                                   % (timeout, self.out[-3:]))
            self.pump(.2)
        return self.done.pop(rid)

    def call(self, method, params=None, timeout=60):
        return self.wait(self.send(method, params), timeout)

    def gcode(self, script, timeout=170):
        """Runs script; returns its error or None"""
        t = time.time()
        r = self.call('gcode/script', {'script': script}, timeout)
        err = r.get('error', {}).get('message')
        print("  %5.1fs %s%s" % (time.time() - t, script.replace('\n', '; ')[:90],
                                 " -> " + err[:200] if err else ""), flush=True)
        return err

    def get(self, obj, key=None):
        st = self.call('objects/query', {'objects': {obj: None}})
        st = st.get('result', {}).get('status', {}).get(obj, {})
        return st if key is None else st.get(key)

    def until(self, fn, timeout):
        end = time.time() + timeout
        while time.time() < end:
            v = fn()
            if v:
                return v
            self.pump(.3)
        return fn()


class U1:
    def __init__(self, run_dir, port):
        self.path = os.path.join(run_dir, 'klippy.sock')
        self.api = Api(self.path)
        self.port = port
        cfg = self.api.get('configfile', 'settings')
        self.gcodes = os.path.expanduser(cfg['virtual_sdcard']['path'])

    def filament(self, lane, state):
        """state: out, in, loaded, or end (the spool ran out behind the port)"""
        req = urllib.request.Request(
            'http://127.0.0.1:%d/peripherals' % self.port,
            json.dumps({'lane': lane, 'state': state}).encode())
        urllib.request.urlopen(req, timeout=10).read()

    def lane(self, n):
        return self.api.get('AFC_lane e%d' % n)

    def feeder(self, n):
        side = 'left' if n < 2 else 'right'
        return self.api.get('filament_feed ' + side, 'extruder%d' % n)

    def head(self):
        name = self.api.get('toolhead', 'extruder')
        return int(name[len('extruder'):] or 0)

    def state(self):
        return self.api.get('print_stats', 'state')

    def prepped(self):
        return self.api.until(
            lambda: all(self.lane(n).get('map') for n in HEADS), 40)

    def mark_loaded(self, *heads):
        # the simulated heads start with filament down to the nozzle
        for n in heads:
            self.api.gcode("SET_LANE_LOADED LANE=e%d" % n)

    def restart(self):
        """Printer off and on ($U1_RESTART does it): AFC keeps which lanes
        are loaded, not their status"""
        time.sleep(3)  # AFC writes its state a moment later
        subprocess.run(os.environ['U1_RESTART'], shell=True, check=True,
                       stdout=subprocess.DEVNULL)
        end = time.time() + 60
        while time.time() < end:
            try:
                self.api = Api(self.path)
                if self.api.get('webhooks', 'state') == 'ready':
                    break
            except (OSError, EOFError, TimeoutError):
                pass
            time.sleep(1)
        check("restarted, PREP done", self.prepped(), self.api.get('webhooks'))
        check("the lanes have filament", self.api.until(
            lambda: all(self.lane(n).get('load') for n in HEADS), 10),
            [(self.lane(n), self.feeder(n)) for n in HEADS])

    def print_file(self, name, body, start="SDCARD_PRINT_FILE FILENAME=%s"):
        os.makedirs(self.gcodes, exist_ok=True)
        with open(os.path.join(self.gcodes, name), 'w') as f:
            f.write(body)
        return self.api.gcode(start % name)

    def printing(self, head):
        """In the file's extrusion lines (M83) with that head"""
        return self.api.until(
            lambda: self.state() == 'printing' and self.head() == head
            and self.api.get('gcode_move', 'gcode_position')[2] < 6
            and self.api.get('gcode_move', 'absolute_extrude') is False
            # PAUSE waits for the file's M109
            and self.api.get('extruder%s' % (head or ''), 'temperature') > 195,
            90)

    def finish(self):
        """Nothing may have gone wrong behind the checks' back"""
        check("Klipper is still ready",
              self.api.get('webhooks', 'state') == 'ready',
              self.api.get('webhooks'))


def lines(n):
    """n * 5 s of extrusion"""
    return "G90\nM83\n" + "".join(
        "G1 X%d E1 F600\n" % (100 if i % 2 else 150) for i in range(n))


START = "G1 X100 Y100 Z5 F6000\n"


# -- scenarios ----------------------------------------------------------------

def s_start(u):
    """Lanes after PREP, head changes through AFC, homing by itself"""
    check("lanes e0-e3 are T0-T3",
          [u.lane(n).get('map') for n in HEADS] == [['T%d' % n] for n in HEADS],
          [u.lane(n).get('map') for n in HEADS])
    u.mark_loaded(*HEADS)
    for n in (1, 3, 0, 2):
        err = u.api.gcode("T%d" % n)
        check("T%d takes head %d" % (n, n), not err and u.head() == n
              and u.api.get('AFC', 'current_load') == 'e%d' % n,
              (err, u.head(), u.api.get('AFC', 'current_load')))


def s_load(u):
    """A load, unload and reload by AFC; the U1's feeder agrees"""
    for step in ("load", "unload", "reload"):
        load = step != "unload"
        err = u.api.gcode("TOOL_%s LANE=e0" % ("LOAD" if load else "UNLOAD"))
        ln, fd = u.lane(0), u.feeder(0)
        check("%s: AFC's lane" % step,
              not err and ln.get('tool_loaded') == load, (err, ln))
        check("%s: the feeder" % step, fd.get('channel_state')
              == ('load_finish' if load else 'unload_finish'), fd)
    check("the heater is off again",
          u.api.get('extruder', 'target') == 0, u.api.get('extruder', 'target'))


def s_screen(u):
    """A load and unload made on the U1's side reach AFC"""
    err = u.api.gcode("G28 X Y\nAUTO_FEEDING EXTRUDER=1 LOAD=1")
    check("the U1 loads head 1", not err, err)
    check("AFC's lane follows the load",
          u.api.until(lambda: u.lane(1).get('tool_loaded'), 15), u.lane(1))
    err = u.api.gcode("AUTO_FEEDING EXTRUDER=1 UNLOAD=1")
    check("the U1 unloads head 1", not err, err)
    check("AFC's lane follows the unload",
          u.api.until(lambda: not u.lane(1).get('tool_loaded'), 15), u.lane(1))


def s_runout(u):
    """The filament ends at the head after a restart and a head change"""
    u.mark_loaded(0, 1)
    u.restart()
    check("AFC still knows which heads are loaded",
          [u.lane(n).get('tool_loaded') for n in HEADS] == [True, True, False, False],
          [u.lane(n).get('tool_loaded') for n in HEADS])
    u.api.gcode("G28")
    u.print_file("runout.gcode", "T0\nM109 S200\n" + START + lines(2)
                 + "T1\nM109 S200\n" + START + lines(40))
    check("printing on head 1", u.printing(1), (u.state(), u.head()))
    u.filament(1, 'out')
    check("the print pauses", u.api.until(lambda: u.state() == 'paused', 20),
          (u.state(), u.lane(1).get('status')))


def s_runout_lane(u):
    """With a runout lane the print goes on there"""
    u.mark_loaded(0, 1)
    u.api.gcode("SET_RUNOUT LANE=e1 RUNOUT=e0")
    u.restart()
    u.api.gcode("G28")
    u.print_file("infinite.gcode", "T1\nM109 S200\n" + START + lines(40))
    check("printing on head 1", u.printing(1), (u.state(), u.head()))
    u.filament(1, 'out')
    check("the print goes on with head 0", u.api.until(
        lambda: u.head() == 0 and u.state() == 'printing'
        and not u.api.get('AFC', 'error_state')
        and u.api.get('AFC', 'current_state') in ('Idle', 'Printing'), 60),
        (u.state(), u.head(), u.api.get('AFC')))
    check("AFC knows the empty head is empty",
          u.api.until(lambda: not u.lane(1).get('tool_loaded'), 10), u.lane(1))


def s_runout_refill(u, load="AUTO_FEEDING EXTRUDER=0 LOAD=1"):
    """The spool ends, new filament goes in and is loaded on the U1"""
    s_feeder_empty(u)
    check("the lane is empty",
          u.api.until(lambda: not u.lane(0).get('tool_loaded'), 15), u.lane(0))
    u.filament(0, 'in')
    check("the feeder takes it", u.api.until(
        lambda: u.feeder(0).get('channel_state') == 'preload_finish', 40), u.feeder(0))
    err = u.api.gcode(load)
    check(load, not err, err)
    check("the lane is loaded",
          u.api.until(lambda: u.lane(0).get('tool_loaded'), 15), u.lane(0))
    resume(u, 0)


def s_runout_refill_afc(u):
    """The spool ends, new filament goes in and is loaded by AFC"""
    s_runout_refill(u, "TOOL_LOAD LANE=e0")


def s_refuse(u):
    """Why the print has to use up the tube: the U1 takes no new filament
    while the head's switch sees the old"""
    u.mark_loaded(0)
    u.filament(0, 'end')
    check("the feeder is empty", u.api.until(
        lambda: u.feeder(0).get('filament_detected') is False, 10), u.feeder(0))
    u.filament(0, 'loaded')     # at the port and still at the head
    check("the feeder refuses new filament", u.api.until(
        lambda: u.feeder(0).get('channel_error') == 'residual_filament', 20),
        u.feeder(0))


def s_tail_change(u):
    """Head changes while the last filament is in the tube"""
    u.mark_loaded(0, 1)
    u.api.gcode("G28")
    u.print_file("tail.gcode", "T0\nM109 S200\n" + START + lines(3)
                 + "T1\nM109 S200\n" + START + lines(3)
                 + "T0\nM109 S200\n" + START + lines(40))
    check("printing on head 0", u.printing(0), (u.state(), u.head()))
    u.filament(0, 'end')
    check("printing on head 1", u.printing(1), (u.state(), u.head()))
    check("back on head 0, printing", u.printing(0),
          (u.state(), u.head(), u.api.get('AFC', 'message')))
    check("its lane is still loaded", u.lane(0).get('tool_loaded'), u.lane(0))
    u.filament(0, 'out')
    check("the print pauses when the head runs empty",
          u.api.until(lambda: u.state() == 'paused', 20), u.state())


def resume(u, head):
    err = u.api.gcode("RESUME", 100)
    e = u.api.get('gcode_move', 'absolute_extrude')
    check("RESUME goes on printing on head %d" % head, not err and u.head() == head
          and u.api.until(lambda: u.state() == 'printing', 20)
          and not u.api.get('AFC', 'error_state'),
          (err, u.state(), u.head(), u.api.get('AFC', 'message')))
    check("still in the file's extruder mode (M83)", e is False, e)


def s_feeder_empty(u):
    """The spool ends behind the feeder: the print uses up the tube, then pauses"""
    u.mark_loaded(0)
    u.api.gcode("G28")
    u.print_file("feeder.gcode", "T0\nM109 S200\n" + START + lines(40))
    check("printing", u.printing(0), u.state())
    u.filament(0, 'end')
    check("AFC says so", u.api.until(
        lambda: any("ran empty" in o for o in u.api.out), 15), u.feeder(0))
    check("the print goes on with the tube", not u.api.until(
        lambda: u.state() != 'printing', 10) and u.lane(0).get('tool_loaded')
        and not u.api.get('AFC', 'error_state'), (u.state(), u.lane(0)))
    check("said once", sum("ran empty" in o for o in u.api.out) == 1)
    u.filament(0, 'out')
    check("the print pauses when the head runs empty",
          u.api.until(lambda: u.state() == 'paused', 20),
          (u.state(), u.lane(0)))


def s_paused_load(u):
    """Unload and load the lane while the print is paused, then RESUME"""
    u.mark_loaded(0)
    u.api.gcode("G28")
    u.print_file("paused.gcode", "T0\nM109 S200\n" + START + lines(60))
    check("printing", u.printing(0), u.state())
    err = u.api.gcode("PAUSE")
    check("paused", not err and u.api.until(lambda: u.state() == 'paused', 20), err)
    for cmd in ("TOOL_UNLOAD LANE=e0", "TOOL_LOAD LANE=e0"):
        err = u.api.gcode(cmd)
        check(cmd, not err and not u.api.get('AFC', 'error_state')
              and u.lane(0).get('tool_loaded') == ('_LOAD' in cmd), (err, u.lane(0)))
    pos = u.api.get('toolhead', 'position')
    check("the head did not go back over the print", pos[2] > 6, pos)
    resume(u, 0)


def s_failed_change(u):
    """A head change to an empty head fails in a print: RESUME waits until
    that head is loaded"""
    u.mark_loaded(0)
    u.filament(1, 'out')
    check("head 1 is empty", u.api.until(
        lambda: not u.lane(1).get('load') and not u.lane(1).get('tool_loaded'),
        20), u.lane(1))
    u.api.gcode("G28")
    u.print_file("failed.gcode", "T0\nM109 S200\n" + START + lines(3)
                 + "T1\nM109 S200\n" + START + lines(40))
    check("the change to the empty head pauses the print", u.api.until(
        lambda: u.state() == 'paused', 120), (u.state(), u.head()))
    err = u.api.gcode("RESUME", 100)
    check("RESUME is refused and names the lane", err and "e1" in err
          and u.state() == 'paused', (err, u.state(), u.head()))
    u.filament(1, 'in')
    check("new filament is in", u.api.until(
        lambda: u.lane(1).get('load'), 60), (u.lane(1), u.feeder(1)))
    err = u.api.gcode("CHANGE_TOOL LANE=e1")
    check("the head is loaded", not err and u.lane(1).get('tool_loaded'),
          (err, u.lane(1), u.api.get('AFC', 'message')))
    resume(u, 1)


def s_map(u):
    """Snapmaker Orca's filament-to-head map: for that print only"""
    u.mark_loaded(*HEADS)
    u.api.gcode("G28")
    u.print_file("map.gcode", "T0\nT1\nT4\nT2\n",
                 "SDCARD_PRINT_FILE_WITH_PARAMETERS FILENAME=%s "
                 "MAP_TABLE=[[0,3],[1,2],[2,2],[3,0],[4,1]] "
                 "FILAMENT_USED_G=[5,5,5,5,5]")
    seen = []

    def done():
        if not seen or seen[-1] != u.head():
            seen.append(u.head())
        return u.state() in ('complete', 'cancelled', 'error')
    u.api.until(done, 90)
    done()
    check("the print is complete", u.state() == 'complete', u.state())
    check("heads 3, 2, 1, 2 in that order", seen[-4:] == [3, 2, 1, 2], seen)
    maps = [u.lane(n).get('map') for n in HEADS]
    check("the lanes have their own tools again",
          maps == [['T%d' % n] for n in HEADS], maps)
    err = u.api.gcode("T3")
    check("T3 is head 3 again", not err and u.head() == 3, (err, u.head()))


def s_info(u):
    """Material and color set on the U1 (screen, RFID) reach AFC and stay"""
    def heads(key):
        return u.api.get('print_task_config', key)
    u.api.gcode("SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=2 VENDOR=Snapmaker "
                "FILAMENT_TYPE=PETG FILAMENT_SUBTYPE=HF "
                "FILAMENT_COLOR_RGBA=2564E8FF")
    check("the U1 has it", heads('filament_type')[2] == 'PETG', heads('filament_type'))
    ok = u.api.until(lambda: u.lane(2).get('material') == 'PETG', 15)
    check("AFC's lane has it", ok and u.lane(2).get('color', '').upper() == '#2564E8',
          (u.lane(2).get('material'), u.lane(2).get('color')))
    u.mark_loaded(2)
    u.api.gcode("G28")
    u.print_file("info.gcode", "T2\nG4 P1000\n")
    u.api.until(lambda: u.state() == 'complete', 60)
    u.api.pump(2)
    check("the U1 still has it after a print",
          (heads('filament_type')[2], heads('filament_sub_type')[2],
           heads('filament_color_rgba')[2]) == ('PETG', 'HF', '2564E8FF'),
          (heads('filament_type'), heads('filament_sub_type'),
           heads('filament_color_rgba')))
    u.api.gcode("SET_MATERIAL LANE=e2 MATERIAL=PLA")
    check("a material set in AFC reaches the U1",
          u.api.until(lambda: heads('filament_type')[2] == 'PLA', 10),
          heads('filament_type'))


SCENARIOS = {n[2:]: f for n, f in list(globals().items()) if n.startswith('s_')}


def main():
    if len(sys.argv) != 4 or sys.argv[3] not in SCENARIOS:
        sys.exit(__doc__ + "scenarios: " + ", ".join(sorted(SCENARIOS)))
    u = U1(sys.argv[1], int(sys.argv[2]))
    print("== %s: %s" % (sys.argv[3], SCENARIOS[sys.argv[3]].__doc__.split('\n')[0]))
    if check("AFC finished PREP", u.prepped(), u.api.get('AFC')):
        try:
            SCENARIOS[sys.argv[3]](u)
        except (TimeoutError, EOFError) as e:
            check("no timeout", False, e)
        u.finish()
    if not all(results):
        skip = ('B:', '// mcu:', '// stepper:', '// kinematic:', '// toolhead:',
                '// gcode', 'echo: extruder', 'echo: bed')
        print("last output:", *[o.replace('\n', ' | ')[:400] for o in u.api.out
                                if not o.startswith(skip)][-25:], sep="\n    ")
    print("%d/%d passed" % (sum(results), len(results)))
    sys.exit(not all(results))


if __name__ == '__main__':
    main()
