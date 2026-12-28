# Test-only Klipper module for emu_kiln_pause.py ([emu_moves]).
#
# Appends each toolhead move as [x, y, z, e] to `file`.
# TEST_GCODE_MODE says whether E is absolute (M82) or relative (M83).
import json

class EmuMoves:
    def __init__(self, config):
        self.printer = config.get_printer()
        # Batch mode ends klippy at the first console error; a printer goes on
        self.printer.lookup_object('gcode').is_fileinput = False
        self.file = open(config.get('file'), "w", buffering=1)
        self.printer.lookup_object('gcode').register_command(
            "TEST_GCODE_MODE", self.cmd_TEST_GCODE_MODE)
        self.printer.register_event_handler("klippy:connect", self._connect)
    def _connect(self):
        toolhead = self.printer.lookup_object('toolhead')
        move = toolhead.move
        def record(pos, speed):
            self.file.write(json.dumps([round(v, 3) for v in pos[:4]]) + "\n")
            return move(pos, speed)
        toolhead.move = record
    def cmd_TEST_GCODE_MODE(self, gcmd):
        now = self.printer.get_reactor().monotonic()
        st = self.printer.lookup_object('gcode_move').get_status(now)
        gcmd.respond_info("E %s" % (
            "absolute" if st['absolute_extrude'] else "relative",))

def load_config(config):
    return EmuMoves(config)
