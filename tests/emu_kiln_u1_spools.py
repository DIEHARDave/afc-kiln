#!/usr/bin/env python3
"""Tag spools on Kiln OS's Snapmaker U1 with this plugin and LaneTag for
Klipper, in kiln-sim (see emu_kiln_u1.py), with a real Moonraker and Spoolman.

usage: emu_kiln_u1_spools.py RUN_DIR CONTROL_PORT SCENARIO
$MOONRAKER is this printer's Moonraker ([spoolman] and Kiln's kiln_lanes in
its config), $SPOOLMAN a Spoolman for tests only: the scenarios add spools.
$LANETAG is LaneTag for Klipper's folder; $U1_RESTART as in emu_kiln_u1.py.
"""
import json, os, random, sys, time, urllib.error, urllib.request

import emu_kiln_u1 as emu
from emu_kiln_u1 import HEADS, START, check, lines

MOONRAKER = os.environ['MOONRAKER'].rstrip('/')
SPOOLMAN = os.environ['SPOOLMAN'].rstrip('/')
sys.path.insert(0, os.path.join(os.environ['LANETAG'], 'tests'))
from helpers import mime_record, type2_tag  # noqa: E402

COLORS = ('D02020', '20A040', '2050D0', 'E0C020')


def http(url, data=None, method=None):
    req = urllib.request.Request(
        url, None if data is None else json.dumps(data).encode(),
        {'Content-Type': 'application/json'}, method=method)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b'null')


class Spool:
    """A spool in Spoolman with a tag on it (known=False: only the tag)"""
    def __init__(self, material='PLA', name='PLA Matte', color='D02020',
                 vendor='Sunlu', known=True, weight=1000):
        self.uid = [4] + [random.randrange(1, 255) for _ in range(6)]
        self.material, self.color, self.name = material, color, name
        text = json.dumps({'protocol': 'openspool', 'version': '1.0',
                           'type': material, 'color_hex': '#' + color,
                           'brand': vendor, 'min_temp': '200',
                           'max_temp': '220'})
        tag = type2_tag(mime_record('application/json', text.encode()),
                        uid=bytes(self.uid))
        self.tag = {'id': 'tag-%02x%02x' % tuple(self.uid[-2:]), 'kind': 'ntag',
                    'uid': self.uid, 'memory': list(tag.memory)}
        self.id = None
        if known:
            api = SPOOLMAN + '/api/v1/'
            maker = http(api + 'vendor', {'name': vendor})
            # weight=None: Spoolman doesn't know the spool's weight
            filament = http(api + 'filament', {
                'name': name, 'vendor_id': maker['id'], 'material': material,
                'color_hex': color, 'density': 1.24, 'diameter': 1.75,
                'settings_extruder_temp': 215,
                **({} if weight is None else {'weight': 1000})})
            self.id = http(api + 'spool', {
                'filament_id': filament['id'],
                **({} if weight is None else {'initial_weight': 1000,
                                              'remaining_weight': weight}),
                'extra': {'card_uids': json.dumps(
                    ''.join('%02X' % b for b in self.uid))}})['id']

    def used(self):
        return http(SPOOLMAN + '/api/v1/spool/%d' % self.id)['used_weight']


class U1(emu.U1):
    def tag(self, head, spool):
        req = urllib.request.Request(
            'http://127.0.0.1:%d/peripherals' % self.port, json.dumps(
                {'tagLane': head, 'tag': spool.tag if spool else None}).encode())
        urllib.request.urlopen(req, timeout=10).read()

    def swap_in(self, spools, wait=6):
        """{head: Spool or None}: the old filament out, that spool in"""
        for n in spools:
            self.filament(n, 'out')
        self.api.until(lambda: False, wait)
        for n, spool in spools.items():
            self.tag(n, spool)
            self.filament(n, 'in')

    def moonraker_spool(self):
        return http(MOONRAKER + '/server/spoolman/spool_id')['result']['spool_id']

    def lane_data(self):
        try:
            return http(MOONRAKER + '/server/database/item?namespace=lane_data'
                        )['result']['value']
        except urllib.error.HTTPError:
            return {}

    def view(self, n):
        """What each side says about head n: (spool, material, color)"""
        lane = self.lane(n)
        data = self.lane_data().get('T%d' % n) or {}
        ptc = self.api.get('print_task_config')
        tags = self.api.get('lanetag_klipper', 'head_spools') or {}

        def rgb(value):
            return (value or '').lstrip('#')[:6].upper()
        return {'AFC': (lane.get('spool_id') or None, lane.get('material'),
                        rgb(lane.get('color'))),
                'lane_data': (data.get('spool_id') or None, data.get('material'),
                              rgb(data.get('color'))),
                'U1': (ptc['filament_type'][n], ptc['filament_sub_type'][n],
                       rgb(ptc['filament_color_rgba'][n])),
                'soft': ptc['filament_soft'][n],
                'LaneTag': tags.get(str(n))}

    def same(self, n, spool, sub='Matte', soft=False, timeout=40):
        """The spool is the same everywhere"""
        want = {'AFC': (spool.id, spool.material, spool.color),
                'lane_data': (spool.id, spool.material, spool.color),
                'U1': (spool.material, sub, spool.color),
                'soft': soft, 'LaneTag': spool.id}
        t = time.time()
        ok = self.api.until(lambda: self.view(n) == want, timeout)
        check("head %d has spool %s everywhere (%.0f s)" % (
            n, spool.id, time.time() - t), ok, (self.view(n), want))

    def gone(self, n, timeout=25):
        ok = self.api.until(lambda: self.view(n)['AFC'][0] is None
                            and self.view(n)['LaneTag'] is None
                            and self.view(n)['lane_data'][0] is None, timeout)
        check("head %d has no spool" % n, ok, self.view(n))

    def only_afc_writes(self):
        data = self.lane_data()
        check("only AFC's lanes in lane_data", set(data) <= {
            'T%d' % n for n in HEADS} and data, sorted(data))
        others = [(k, v) for k, v in data.items()
                  if str(v.get('writer', 'AFC')).upper() != 'AFC'
                  or [x for x in v if 'nfc' in x or 'lanetag' in x]]
        check("no other writer in them", not others, others)


def s_insert(u):
    """Four tagged spools put in at once"""
    kinds = (('PLA', 'PLA Matte Red', 'Matte', False),
             ('PETG', 'PETG HF Green', 'HF', False),
             ('TPU', 'TPU 95A', '95A', True), ('PLA', 'Sunny', 'Basic', False))
    spools = [Spool(m, name, COLORS[n]) for n, (m, name, _, _) in enumerate(kinds)]
    u.swap_in(dict(enumerate(spools)))
    for n, spool in enumerate(spools):
        u.same(n, spool, kinds[n][2], kinds[n][3])
    u.only_afc_writes()
    # a print's end makes AFC write the lanes to the U1 once more
    u.api.gcode("SET_SPOOL_ID LANE=e0 SPOOL_ID=%d" % spools[0].id)
    u.same(0, spools[0])


def s_restart(u):
    """The tags are read before AFC's PREP; then a start without tags"""
    spools = [Spool(name='PLA Silk', color=c) for c in COLORS]
    for n, spool in enumerate(spools):
        u.tag(n, spool)
    u.restart()
    for n, spool in enumerate(spools):
        u.same(n, spool, 'Silk')
    for n in HEADS:
        u.tag(n, None)
    u.restart()
    u.api.until(lambda: False, 12)
    for n, spool in enumerate(spools):
        u.same(n, spool, 'Silk')
    u.only_afc_writes()


def s_swap(u):
    """Two spools change places, one goes back in, one without a tag"""
    a, b = Spool(color=COLORS[0]), Spool(color=COLORS[1])
    u.swap_in({0: a, 1: b})
    u.same(0, a), u.same(1, b)
    u.swap_in({0: b, 1: a})
    u.same(0, b), u.same(1, a)
    u.swap_in({0: b})
    u.same(0, b)
    u.filament(1, 'out')
    u.gone(1)
    u.tag(1, None)
    u.filament(1, 'in')
    u.api.until(lambda: False, 15)
    u.gone(1)
    # fast: out and in again before AFC noticed anything
    u.swap_in({0: a}, wait=1)
    u.same(0, a)


def s_unknown(u):
    """A tag that is new in Spoolman and has no weight (LaneTag adds the
    spool with 1000 g), and spools AFC refuses: no weight, and used up"""
    a = Spool()
    new = Spool('PETG', color=COLORS[2], known=False)
    empty = Spool(color=COLORS[3], weight=0)
    bare = Spool('PETG', color=COLORS[1], weight=None)
    u.swap_in({0: a, 1: new, 2: empty, 3: bare})
    u.same(0, a)
    uid = ''.join('%02X' % b for b in new.uid)

    def added():
        return [s for s in http(SPOOLMAN + '/api/v1/spool')
                if uid in s['extra'].get('card_uids', '')]
    check("the new tag's spool is in Spoolman once",
          u.api.until(lambda: len(added()) == 1, 30), added())
    record = added()[0]
    check("with 1000 g, and no weight on its filament",
          record.get('remaining_weight') == 1000
          and record['filament'].get('weight') is None, record)
    new.id = record['id']
    u.same(1, new, sub='Basic')
    check("LaneTag says the weight is assumed", any(
        '1000 g assumed' in o for o in u.api.out), u.api.out[-20:])
    for n, why in ((2, 'no filament left'), (3, 'no weight')):
        check("head %d: %s" % (n, why), u.api.until(
            lambda: any('toolhead %d: AFC refuses' % (n + 1) in o and why in o
                        for o in u.api.out)
            and u.view(n)['AFC'][0] is None and u.view(n)['LaneTag'] is None, 20),
            u.view(n))
    check("the known spool's weight is left alone",
          http(SPOOLMAN + '/api/v1/spool/%d' % bare.id
               ).get('remaining_weight') is None)
    check("the tag's own material on that lane", u.api.until(
        lambda: u.view(3)['AFC'] == (None, 'PETG', COLORS[1])
        and u.view(3)['U1'][::2] == ('PETG', COLORS[1]), 30), u.view(3))
    # another spool's tag at the same head, without filament moving
    u.tag(0, bare)
    u.api.gcode("FILAMENT_DT_UPDATE CHANNEL=0")
    u.gone(0)
    check("head 0 has that tag's material", u.api.until(
        lambda: u.view(0)['AFC'][1:] == ('PETG', COLORS[1]), 20), u.view(0))
    u.api.until(lambda: False, 8)
    check("and keeps it", u.view(0)['AFC'] == (None, 'PETG', COLORS[1])
          and u.view(0)['U1'][0] == 'PETG', u.view(0))


def s_panel(u):
    """A spool chosen on the AFC panel, over what the tag says"""
    a, b = Spool(), Spool('TPU', 'TPU 95A HF', COLORS[1])
    u.swap_in({0: a})
    u.same(0, a)
    u.api.gcode("SET_SPOOL_ID LANE=e0 SPOOL_ID=%d" % b.id)
    u.same(0, b, '95A HF', True)
    u.restart()                 # the tag is read again: it has the last word
    u.same(0, a)
    u.api.gcode("SET_SPOOL_ID LANE=e0 SPOOL_ID=")
    u.gone(0)
    u.api.until(lambda: False, 8)
    u.gone(0)
    u.only_afc_writes()


def s_print(u):
    """Active spool and used filament follow the heads, with a filament map"""
    spools = [Spool(color=c) for c in COLORS]
    u.swap_in(dict(enumerate(spools)))
    for n, spool in enumerate(spools):
        u.same(n, spool)
    for n in HEADS:
        u.filament(n, 'loaded')
    u.mark_loaded(*HEADS)
    u.api.gcode("G28")
    # the file's T0 is on head 2, its T1 on head 3
    for tool, head in ((0, 2), (1, 3)):
        u.api.gcode("SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER=%d MAP_EXTRUDER=%d"
                    % (tool, head))
    body = "T0\nM104 S200\nM109 S200\n" + START + lines(3) \
        + "G1 Z5\nG90\nT1\nM104 S200\nM109 S200\n" + START + lines(3)
    err = u.print_file("spools.gcode", body)
    check("the print starts", not err, err)
    for head in (2, 3):
        check("head %d prints" % head, u.printing(head),
              (u.head(), u.state(), u.api.out[-3:]))
        check("its spool is Moonraker's active one", u.api.until(
            lambda: u.moonraker_spool() == spools[head].id, 15),
            (u.moonraker_spool(), [s.id for s in spools]))
    check("the print ends", u.api.until(lambda: u.state() == 'complete', 120),
          u.state())
    check("Spoolman booked the filament on those two only", u.api.until(
        lambda: [s.used() > 0 for s in spools] == [False, False, True, True], 20),
        [s.used() for s in spools])
    for n, spool in enumerate(spools):
        u.same(n, spool)
    u.only_afc_writes()


def s_before(u):
    """Spools LaneTag kept before AFC was installed"""
    a = Spool()
    folder = os.path.dirname(u.api.call('info')['result']['config_file'])
    path = os.path.join(folder, 'lanetag_head_spools.json')
    for n in HEADS:
        u.tag(n, None)
    with open(path, 'w') as f:
        json.dump({'1': a.id}, f)
    u.api.gcode("SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=0 FILAMENT_TYPE=PLA"
                " FILAMENT_SUBTYPE=Matte FILAMENT_COLOR_RGBA=D02020FF VENDOR=Sunlu")
    u.restart()
    u.same(0, a)
    with open(path) as f:
        kept = json.load(f)
    check("LaneTag keeps none itself", not kept, kept)


SCENARIOS = {n[2:]: f for n, f in list(globals().items()) if n.startswith('s_')}


if __name__ == '__main__':
    emu.U1, emu.SCENARIOS = U1, SCENARIOS
    emu.main()
