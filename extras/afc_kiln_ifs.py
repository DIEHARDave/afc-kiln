# The AD5X's part of afc_kiln.py: Flashforge's IFS as an AFC unit.
#
# - AFC's hardcoded unit-type lists learn the "IFS" type of afc_ifs/AFC_IFS.py;
# - another AFC unit in place of the IFS (AFC/afc_unit.cfg, which
#   afc_unit.example.cfg starts): with an [AFC_FF] section in the config,
#   the IFS unit sections of printers/ifs.cfg are dropped and [AFC_FF]
#   (afc_ifs/AFC_FF.py, the AD5X head sensor as AFC's toolhead sensor) is
#   created before [AFC_extruder] needs it;
# - KILN_AFCLite, which this plugin replaced, is removed.
#
# Copyright (C) 2026 DIEHARDave. GPLv3, like Klipper and AFC.

import ast
import configparser
import importlib
import json
import logging
import os
import re
import shutil

IFS_TYPE = 'IFS'
# Section of afc_ifs/AFC_FF.py: its presence switches to another AFC unit
FF_SECTION = 'AFC_FF'

# KILN_AFCLite (plugin "afclite") is replaced by this plugin. Both make the
# AFC object and CHANGE_TOOL, so they can't start together; Kiln's
# ad5x_plugins defaults (its [ad5x_plugins] options override them).
AFCLITE = 'afclite'
AFCLITE_SPOOL_PREFIX = 'kiln_afclite_spool_e'
KILN_PATHS = {
    'plugins_file': '/home/klipper/printer_data/config/plugins.cfg',
    'moonraker_file': '/home/klipper/printer_data/config/moonraker-plugins.conf',
    'user_dir': '/data/ad5x/plugins',
    'moonraker_restart_file': '/data/ad5x/kiln-update/restart-moonraker',
}
# ad5x_plugins' include line: [include <dir>/<name>/plugi[n].cfg]
INCLUDE_RE = re.compile(r"^\s*\[include\s+\S*/(?P<name>[A-Za-z0-9_.-]+)/"
                        r"plugi(?:n|\[n\])\.cfg\s*\]\s*$")
# AFC_IFS reads this next to AFC's VarFile: lane spools to keep at its
# first spool sync (afclite's, or Kiln's spoolman slots)
SEED_SUFFIX = '.afclite-spools.json'


def _write_atomic(path, text):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write(text)
    os.replace(tmp, path)


def _afclite_spools(config):
    """slot -> spool ID afclite kept in save_variables (it uses Kiln's
    spoolman slots instead when that plugin is on; AFC_IFS reads those)."""
    if not config.has_section('save_variables'):
        return {}
    path = config.getsection('save_variables').get('filename', None,
                                                     note_valid=False)
    if not path:
        return {}
    vars_ = configparser.ConfigParser()
    try:
        vars_.read(os.path.expanduser(path))
        items = vars_.items('Variables') if vars_.has_section('Variables') else []
    except configparser.Error:
        return {}
    spools = {}
    for key, val in items:
        if not key.startswith(AFCLITE_SPOOL_PREFIX):
            continue
        try:
            slot = int(key[len(AFCLITE_SPOOL_PREFIX):]) + 1
            sid = int(ast.literal_eval(val) or 0)
        except (ValueError, SyntaxError, TypeError):
            continue
        if 1 <= slot <= 16 and sid > 0:
            spools[str(slot)] = sid
    return spools


def retire_afclite(config):
    """Disable and delete KILN_AFCLite. Returns True when it was enabled in
    this Klipper start (Klipper then has to restart without it)."""
    opts = dict(KILN_PATHS)
    if config.has_section('ad5x_plugins'):
        sect = config.getsection('ad5x_plugins')
        for key in opts:
            opts[key] = sect.get(key, opts[key], note_valid=False)
    pdir = os.path.join(opts['user_dir'], AFCLITE)
    try:
        with open(opts['plugins_file']) as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    def is_afclite(line):
        m = INCLUDE_RE.match(line)
        return m is not None and m.group('name') == AFCLITE
    keep = [l for l in lines if not is_afclite(l)]
    enabled = len(keep) != len(lines)
    try:
        with open(os.path.join(pdir, 'plugin.json')) as f:
            installed = json.load(f).get('name') == AFCLITE
    except (OSError, ValueError, AttributeError):
        installed = False
    if not enabled and not installed:
        return False
    # Switching over from afclite: the lane spools it had, for AFC_IFS's
    # first spool sync (an afclite that was already off left AFC in charge)
    if enabled and config.has_section('AFC'):
        var = config.getsection('AFC').get('VarFile', None, note_valid=False)
        if var:
            try:
                os.makedirs(os.path.dirname(var), exist_ok=True)
                _write_atomic(var + SEED_SUFFIX,
                              json.dumps({'slots': _afclite_spools(config)}))
            except OSError as e:
                logging.warning("afc_kiln: can't write %s: %s",
                                var + SEED_SUFFIX, e)
    if enabled:
        _write_atomic(opts['plugins_file'], "\n".join(keep) + "\n")
    # Its Moonraker part (update_manager entry) goes too; Moonraker would
    # stop on an include of a file that is gone
    mr_changed = False
    try:
        with open(opts['moonraker_file']) as f:
            mr = f.read().splitlines()
        mine = '/%s/moonraker.conf' % AFCLITE
        mr_keep = [l for l in mr if not (l.strip().startswith('[include')
                                         and mine in l)]
        if mr_keep != mr:
            _write_atomic(opts['moonraker_file'], "\n".join(mr_keep) + "\n")
            mr_changed = True
    except OSError:
        pass
    if installed:
        if os.path.islink(pdir):
            os.unlink(pdir)
        else:
            shutil.rmtree(pdir)
    if mr_changed:
        try:
            with open(opts['moonraker_restart_file'], 'w') as f:
                f.write("plugins\n")
        except OSError as e:
            logging.info("afc_kiln: %s: %s", opts['moonraker_restart_file'], e)
    logging.info("afc_kiln: retired afclite (was %s%s)",
                 "enabled" if enabled else "disabled",
                 ", deleted %s" % pdir if installed else "")
    return enabled


def _teach_unit_type():
    # AFC keeps per-type behavior in module-level lists; IFS lanes behave
    # like OpenAMS lanes (one sensor per lane, no lane stepper).
    lane_mod = importlib.import_module('extras.AFC_lane')
    try:
        unit_mod = importlib.import_module('extras.AFC_unit')
    except ModuleNotFoundError:
        unit_mod = importlib.import_module('afc_lib.unit')
    for lst in (lane_mod.ONLY_LOAD_TYPES, lane_mod.EXCLUDE_TYPES,
                unit_mod.SENSORLESS_UNITS):
        if IFS_TYPE not in lst:
            lst.append(IFS_TYPE)


def drop_ifs_unit(fileconfig):
    """Remove the IFS unit's sections (printers/ifs.cfg's [AFC_IFS IFS], its hub,
    and every lane whose unit is an AFC_IFS unit) from Klipper's parsed
    config, for another AFC unit in place of the IFS. Returns their names."""
    sections = fileconfig.sections()
    units = [s.split(None, 1)[1] for s in sections
             if s.startswith('AFC_IFS ') and len(s.split()) == 2]
    if not units:
        return []
    drop = ['AFC_IFS %s' % (u,) for u in units]
    hubs = set()
    for u in units:
        sec = 'AFC_IFS %s' % (u,)
        hubs.add(fileconfig.get(sec, 'hub') if fileconfig.has_option(sec, 'hub') else u)
    used_hubs = set()
    for s in sections:
        parts = s.split()
        if len(parts) != 2 or s in drop:
            continue
        unit = (fileconfig.get(s, 'unit') if fileconfig.has_option(s, 'unit') else '')
        if parts[0] in ('AFC_lane', 'AFC_stepper') and unit.split(':')[0] in units:
            drop.append(s)
        elif fileconfig.has_option(s, 'hub'):
            used_hubs.add(fileconfig.get(s, 'hub'))
    drop += ['AFC_hub %s' % (h,) for h in sorted(hubs - used_hubs)
             if fileconfig.has_section('AFC_hub %s' % (h,))]
    for s in drop:
        fileconfig.remove_section(s)
    return drop


class IfsPart:
    """The steps afc_kiln.KilnAFC runs for the AD5X, in this order."""
    def __init__(self, core):
        self.core = core

    def prepare(self, config):
        """Before AFC is looked for"""
        # ENABLE_PLUGIN NAME=afc with afclite still on: this start has
        # both, which can't work. Drop afclite, then restart without it.
        try:
            was_on = retire_afclite(config)
        except OSError as e:
            raise config.error(
                "afc_kiln: can't remove afclite (KILN_AFCLite): %s. Run "
                "DISABLE_PLUGIN NAME=afclite, then REMOVE_PLUGIN NAME=afclite"
                % (e,))
        if not was_on:
            return
        reactor = self.core.printer.get_reactor()
        reactor.register_callback(
            lambda e: self.core.printer.request_exit('restart'),
            reactor.monotonic() + 2.)
        raise config.error(
            "KILN_AFC replaces afclite (KILN_AFCLite): afclite is now "
            "disabled and deleted. Klipper restarts without it in a moment.")

    def modules_ready(self):
        """AFC's modules can be imported"""
        _teach_unit_type()

    def adapt_config(self, config):
        """Change the parsed config; returns the sections taken out"""
        if not config.has_section(FF_SECTION):
            return []
        return drop_ifs_unit(config.fileconfig)

    def load_first(self, config):
        """Create what has to exist before AFC's own sections load"""
        if not config.has_section(FF_SECTION):
            return
        # [AFC_extruder extruder] (printers/ifs.cfg) comes before the unit
        # file's [AFC_FF] and looks AFC_FF's head sensor up when it loads
        self.core.load_object(config, FF_SECTION)
        logging.info("afc_kiln: another AFC unit in place of the IFS; "
                     "dropped %s", ", ".join(self.core.dropped) or "nothing")


def load_part(core):
    return IfsPart(core)
