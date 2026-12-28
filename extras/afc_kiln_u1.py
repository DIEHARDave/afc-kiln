# The Snapmaker U1's part of afc_kiln.py.
#
# AFC has its own support for the U1 (each head is a standalone lane); it is
# used as it is. This file adds what the U1 and AFC don't tell each other:
#
#   - filament that runs out at the head: AFC only acts on a lane it loaded
#     itself since Klipper started, and otherwise prints on without filament;
#   - the feeder of the head in use runs empty: a message, and the print goes
#     on until the filament ends at the head. The U1 takes no new filament
#     while the head's switch sees any, so a pause at the feeder would leave a
#     full tube that has to come out by hand;
#   - a load made on the U1 (screen, AUTO_FEEDING) marks AFC's lane loaded;
#   - material, color and vendor set on the U1 (screen, RFID tag) go into
#     AFC's lane, and AFC doesn't write its empty values over them;
#   - a lane's Spoolman spool shows on the U1 with its sub-type (AFC writes
#     NONE, and Orca then finds no matching filament) and the U1's flag for
#     soft filament;
#   - filament pulled out of the feeder takes the lane's spool with it;
#   - the filament to head map of Snapmaker Orca and the screen applies from
#     the print's first line and ends with that print.
#
# Copyright (C) 2026 DIEHARDave
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging

POLL = 1.
FEEDER_EMPTY_POLLS = 2      # in a row, before it is said
DIFFERENT_POLLS = 5         # in a row, before the U1 gets the lane's spool again
OUT_POLLS = 2               # in a row, before a lane without filament is cleared
DEFAULT_SUB_TYPE = 'Basic'  # the U1's name for a filament without one
DEFAULT_WEIGHT = 1000.      # g; web pages draw a lane of 0 g as an empty spool


def set_value(value):
    """The U1 writes NONE for what it doesn't know"""
    return value if value and str(value).upper() != 'NONE' else ''


def head_filament(config, index):
    """One head's entry in print_task_config: (material, color, vendor)"""
    def at(key):
        values = config.get(key) or []
        return values[index] if index < len(values) else ''
    material = set_value(at('filament_type'))
    color = at('filament_color_rgba') or ''
    return (material,
            '#' + color[:6].upper() if material and len(color) >= 6 else '',
            set_value(at('filament_vendor')) if material else '')


def same_filament(lane, filament):
    """lane has head_filament()'s material and color"""
    return ((lane.material or '').upper() == filament[0].upper()
            and '#' + (lane.color or '').lstrip('#').upper()
            == (filament[1] or '#'))


def sub_type(name, known, now):
    """The U1's sub-type of a Spoolman filament: the longest of the U1's
    names (known) in the filament's name, else what the U1 has (a tag's)"""
    words = ' %s ' % ' '.join((name or '').replace('-', ' ').split()).upper()
    found = [k for k in known
             if ' %s ' % k.replace('-', ' ').upper() in words]
    return max(found, key=len) if found else set_value(now) or DEFAULT_SUB_TYPE


def plan_tool_map(table, used, tool_cmds, lane_of_head):
    """AFC's tools to move for the U1's map: {'T0': lane name}

    table: head of each tool; used: tools this print names or uses;
    tool_cmds: AFC's {'T0': lane name}; lane_of_head: {head: lane name}"""
    changes = {}
    for i, head in enumerate(table or []):
        tool = 'T%d' % i
        lane = lane_of_head.get(head)
        if lane is None or tool_cmds.get(tool) == lane:
            continue
        # The U1 has 32 tools, and the unused ones all point at head 0
        if tool in tool_cmds or i in used:
            changes[tool] = lane
    return changes


class U1Part:
    def __init__(self, core):
        self.core = core
        self.printer = core.printer
        self.reactor = core.printer.get_reactor()
        self.afc = self.task = None
        self.feeder_state = {}      # lane name: the feeder's last state
        self.feeder_empty = {}      # lane name: polls in a row
        self.filament = {}          # lane name: the U1's last head_filament()
        self.different = {}         # lane name: (what the U1 has, polls)
        self.out = {}               # lane name: polls in a row
        self.sub_types = []         # the U1's names for them
        self.hooked = False
        self.saved_map = None       # AFC's own map while a print has another

    def prepare(self, config):
        # Registered before AFC's handler of the same event, which writes
        # AFC's map to the U1 at the end of a print
        self.printer.register_event_handler('print_stats:stop',
                                            self._restore_map)
        self.printer.register_event_handler('klippy:ready', self._ready)

    def modules_ready(self):
        pass

    def adapt_config(self, config):
        return []

    def load_first(self, config):
        pass

    def _ready(self):
        self.afc = self.printer.lookup_object('AFC', None)
        self.task = self.printer.lookup_object('print_task_config', None)
        if self.afc is None or self.task is None:
            return
        self._hook_filament_info()
        for name in ('SDCARD_PRINT_FILE', 'SDCARD_PRINT_FILE_WITH_PARAMETERS'):
            self._hook_print_start(name)
        self.reactor.register_timer(self._poll,
                                    self.reactor.monotonic() + POLL)

    def _lanes(self):
        return [lane for lane in self.afc.lanes.values()
                if lane.extruder_obj.is_standalone()]

    def _say(self, msg):
        logging.info("afc_kiln: %s", msg)
        self.afc.logger.info(msg)

    # -- filament that runs out -----------------------------------------------

    def _hook_runout(self):
        for lane in self._lanes():
            helper = getattr(lane.extruder_obj.fila_tool_start,
                             'runout_helper', None)
            if helper is None:
                continue

            def runout(eventtime, lane=lane,
                       afc_runout=helper._runout_event_handler):
                self._runout(lane, eventtime, afc_runout)
            helper._runout_event_handler = runout

    def _runout(self, lane, eventtime, afc_runout):
        """AFC's handler wants the lane TOOLED or LOADED. Lanes only get
        there in a load, not in a head change, and a restart forgets it."""
        state = type(lane.status)
        before = lane.status
        fix = lane.tool_loaded and before not in (state.TOOLED, state.LOADED)
        logging.info("afc_kiln: runout at the head of %s (%s%s)", lane.name,
                     before, "" if lane.tool_loaded else ", not loaded")
        if fix:
            lane.status = state.TOOLED
        try:
            afc_runout(eventtime)
        finally:
            if fix and lane.status == state.TOOLED:
                lane.status = before

    def _check_feeder(self, lane, feeder):
        """Only a message: the runout itself is at the head (_runout)"""
        ext = lane.extruder_obj
        if feeder.get('filament_detected') is not False:
            self.feeder_empty.pop(lane.name, None)
            return
        if (not lane.tool_loaded or not ext.on_shuttle()
                or self.afc.in_toolchange or self.afc.error_state
                or not self.afc.function.is_printing()):
            return
        n = self.feeder_empty[lane.name] = (
            self.feeder_empty.get(lane.name, 0) + 1)
        if n == FEEDER_EMPTY_POLLS:
            self._say("The feeder of %s ran empty: printing on with the "
                      "filament left in its tube" % lane.name)

    def _check_left_empty(self, lane, feeder):
        """The head a runout lane took over from: AFC keeps it loaded, and a
        later T command would print with the empty head"""
        ext = lane.extruder_obj
        if (lane.tool_loaded and feeder.get('filament_detected') is False
                and not ext.tool_start_state and not ext.on_shuttle()
                and not self.afc.in_toolchange):
            lane.set_tool_unloaded(gcmd="callback")
            lane.set_unloaded(gcmd="callback")
            self.afc.save_vars()

    # -- loads and filament info from the U1 ----------------------------------

    def _poll(self, eventtime):
        if self.afc.prep_done:
            if not self.hooked:
                self.hooked = True
                self._hook_runout()     # AFC has its lanes only now
            for lane in self._lanes():
                try:
                    feeder = lane._feed_obj.get_status(eventtime).get(
                        lane.feed_channel, {})
                    self._check_filament(lane, feeder)
                    self._check_load(lane, feeder)
                    self._check_feeder(lane, feeder)
                    self._check_left_empty(lane, feeder)
                    self._check_out(lane, feeder)
                except Exception:
                    logging.exception("afc_kiln: lane %s", lane.name)
        return self.reactor.monotonic() + POLL

    def _head_filament(self, lane):
        return head_filament(self.task.print_task_config,
                             lane.lane_extruder_index)

    def _check_filament(self, lane, feeder):
        filament = self._head_filament(lane)
        if lane.spool_id:
            self._show_spool(lane, filament)
            return
        if (feeder.get('filament_detected') is False
                and not lane.extruder_obj.tool_start_state):
            return      # what the U1 still has is gone; see _check_out
        if filament == self.filament.get(lane.name) and lane.material:
            return
        self.filament[lane.name] = filament
        if not filament[0] or same_filament(lane, filament):
            return
        lane.material, lane.color, vendor = filament
        if vendor:
            lane.spool_vendor = vendor
        lane.send_lane_data()
        self.afc.save_vars()

    def _show_spool(self, lane, filament):
        """A lane with a Spoolman spool keeps that spool's values, and the U1
        shows them (it has the tag's own after a read). Not at once: a new
        spool's tag comes just before its spool."""
        i = lane.lane_extruder_index
        now = self.task.print_task_config['filament_sub_type'][i]
        same = (same_filament(lane, filament) and now
                == sub_type(lane.filament_name, self.sub_types, now))
        if (same or not lane.material
                or not lane.load_state or self.afc.function.is_printing()):
            self.different.pop(lane.name, None)
            return
        last, n = self.different.get(lane.name, (None, 0))
        n = n + 1 if last == (filament, now) else 1
        self.different[lane.name] = ((filament, now), n)
        if n == DIFFERENT_POLLS:    # once: the U1 may not know the material
            self.afc.spool.set_snapmaker_filament_params(lane)

    def _check_out(self, lane, feeder):
        """AFC leaves the spool on the lane when the filament is pulled out,
        and the next one would be printed, and booked, as the old"""
        if (feeder.get('filament_detected') is not False
                or lane.extruder_obj.tool_start_state
                or not (lane.spool_id or lane.material or lane.color)
                or lane.remember_spool or self.afc.in_toolchange
                or self.afc.function.is_printing()):
            self.out.pop(lane.name, None)
            return
        n = self.out[lane.name] = self.out.get(lane.name, 0) + 1
        if n < OUT_POLLS:
            return
        self.out.pop(lane.name)
        self.afc.spool.clear_values(lane)
        self.afc.save_vars()

    def _check_load(self, lane, feeder):
        state = feeder.get('channel_state')
        if self.afc.in_toolchange or self.afc.function.is_printing():
            return
        if str(getattr(self.afc.current_state, 'value',
                       self.afc.current_state)) not in ('Idle', 'Error'):
            return      # AFC's own load: it marks the lane
        # Only a change counts: UNSET_LANE_LOADED must stay unset
        if state == self.feeder_state.get(lane.name):
            return
        self.feeder_state[lane.name] = state
        if state == 'unload_finish' and lane.tool_loaded:
            # The head's switch still sees the tip, so AFC can't tell
            lane.set_tool_unloaded(gcmd="callback")
            self.afc.save_vars()
            self._say("%s was unloaded by the U1" % lane.name)
        if (state != 'load_finish' or not lane.load_state or lane.tool_loaded
                or lane.extruder_obj.lane_loaded is not None):
            return
        if not lane.spool_id and not lane.weight:
            lane.weight = DEFAULT_WEIGHT
        lane.set_tool_loaded(gcmd="callback")
        self.afc.save_vars()
        self._say("%s was loaded by the U1" % lane.name)

    def _hook_filament_info(self):
        """AFC writes a lane's material and color to the U1 at every start and
        at the end of every print, with sub-type NONE. A lane that knows
        nothing, or nothing new, would only erase what the U1 has (and Orca
        reads)."""
        spool = self.afc.spool
        # The U1's names, as Snapmaker writes them ("95A HF", "Silk")
        try:
            from extras.filament_protocol import (
                FILAMENT_PROTO_SUB_TYPE_MAPPING as known)
            self.sub_types = [k for k in known if set_value(k)]
        except ImportError:
            pass
        params = self.printer.lookup_object('filament_parameters', None)
        write = spool.set_snapmaker_filament_params

        def write_new(lane):
            if not lane.spool_id:
                filament = self._head_filament(lane)
                if not lane.material or same_filament(lane, filament):
                    return
            i = lane.lane_extruder_index
            before = self.task.print_task_config
            write(lane)
            now = self.task.print_task_config       # a new one, if it wrote
            material = set_value(now['filament_type'][i])
            if now is before or not material:
                return
            same = before['filament_type'][i] == material
            now['filament_sub_type'][i] = sub_type(
                lane.filament_name, self.sub_types,
                before['filament_sub_type'][i] if same else '')
            if params is not None:
                now['filament_soft'][i] = bool(params.get_is_soft(
                    now['filament_vendor'][i], material,
                    now['filament_sub_type'][i]))
            self._save_task()
        spool.set_snapmaker_filament_params = write_new

    def _save_task(self):
        from extras.print_task_config import DEFAULT_PRINT_TASK_CONFIG
        self.printer.update_snapmaker_config_file(
            self.task.config_path, self.task.print_task_config,
            DEFAULT_PRINT_TASK_CONFIG)

    # -- the print's filament to head map -------------------------------------

    def _hook_print_start(self, name):
        gcode = self.printer.lookup_object('gcode')
        start = gcode.register_command(name, None)
        if start is None:
            return

        def print_file(gcmd):
            self._restore_map()
            start(gcmd)
            # The file's first line comes after this command
            try:
                self._use_map()
            except Exception:
                logging.exception("afc_kiln: filament to head map")
        gcode.register_command(name, print_file, desc=getattr(
            gcode, 'gcode_help', {}).get(name))

    def _use_map(self):
        afc = self.afc
        used = set()
        for key in ('filament_used_g', 'filament_used_mm'):
            amounts = self.task.print_task_config_2.get(key) or []
            used.update(i for i, amount in enumerate(amounts) if amount)
        changes = plan_tool_map(
            self.task.print_task_config['extruder_map_table'], used,
            afc.tool_cmds,
            {lane.lane_extruder_index: lane.name for lane in self._lanes()})
        if not changes:
            return
        self.saved_map = (dict(afc.tool_cmds),
                          {lane: (list(lane.map), lane.current_map)
                           for lane in self._lanes()})
        for tool, name in changes.items():
            # Above T3 the U1's own macro goes on choosing the head, from the
            # same table; the lane's map is for M104/M109 T<n>
            afc.spool._set_map(afc.lanes[name],
                               afc.lanes.get(afc.tool_cmds.get(tool)),
                               tool, sync=False)
        afc.save_vars()
        self._say("This print's filament map: " + ", ".join(
            "%s is %s" % c for c in sorted(changes.items())))

    def _restore_map(self):
        if self.saved_map is None:
            return
        tool_cmds, lanes = self.saved_map
        self.saved_map = None
        self.afc.tool_cmds.clear()
        self.afc.tool_cmds.update(tool_cmds)
        for lane, (tools, current) in lanes.items():
            lane.map, lane.current_map = tools, current
            lane.send_lane_data()
        self.afc.save_vars()


def load_part(core):
    return U1Part(core)
