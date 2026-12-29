# KILN_AFC bootstrap: runs AFC-Klipper-Add-On (the AFC Project) on Kiln OS.
#
# Kiln's Klipper lives on a read-only squashfs, so AFC's modules cannot be
# linked into klippy/extras the way install-afc.sh does it. Kiln's plugin
# loader (ad5x_plugins) only takes lowercase module names, and AFC asks
# Klipper for its own helper objects with printer.load_object(), which only
# looks in klippy/extras. This module bridges both:
#
# - extras.__path__ gets the plugin's afc_ifs/ folder and the AFC checkout's
#   extras/ folder, so "from extras.AFC_utils import ..." resolves;
# - sys.path gets the AFC checkout's lib/src, where newer AFC keeps part of
#   its code (the afc_lib package, which AFC's installer adds with pip);
# - printer.load_object is wrapped so a section or object named after a
#   module in those folders (AFC, AFC_lane lane1, AFC_spool, ...) is created
#   from there, the way Klipper's own load_object would.
# What only one printer needs is in that printer's own module
# (PRINTER_PARTS; afc_kiln_ifs.py for the AD5X) and settings (printers/).
#
# Two things change in AFC: a lane loaded while the print is paused leaves
# the saved position to RESUME (_restore_pos), and after a tool change that
# failed in a print RESUME waits for the right lane (_resume).
#
# Since plugin API 1.7 Kiln loads both folders itself (plugin.json
# module_dirs; AFC is a git submodule at the tested commit). The bridge
# stays for an afc_path of your own and for a first start where the
# submodule isn't fetched yet (this module fetches it, then Kiln's module
# list is made already). Both import the same extras.<name> modules.
#
# ad5x_plugins creates [afc_kiln] while it loads plugins, which is before
# Klipper reaches the AFC sections, so the wrapper is in place in time.
#
# Copyright (C) 2026 DIEHARDave. GPLv3, like Klipper and AFC.

import importlib
import json
import logging
import os
import re
import subprocess
import sys

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
DEFAULT_AFC_DIR = os.path.join(PLUGIN_DIR, 'AFC-Klipper-Add-On')
# The AFC commit this plugin is tested with; the plugin's own checkout
# (DEFAULT_AFC_DIR) is brought to it at each Klipper start, so a plugin
# update from Moonraker's update manager also updates AFC
AFC_COMMIT_FILE = os.path.join(PLUGIN_DIR, 'AFC_COMMIT')
AFC_REPO = 'https://github.com/AFCProject/AFC-Klipper-Add-On.git'
GIT_TIMEOUT = 300
UNIT_DIR = os.path.join(PLUGIN_DIR, 'afc_ifs')
# Which printer this is, and the module in extras/ with its part of the
# plugin. A printer's settings are in printers/ (plugin.json "parts": Kiln
# includes the file that fits the printer, right after plugin.cfg).
DEVICE_FILE = '/etc/kiln/device.json'
DEFAULT_PRINTER = 'ad5x'
PRINTER_PARTS = {'ad5x': 'afc_kiln_ifs'}
# Kiln restarts Moonraker when this file appears
MOONRAKER_RESTART_FILE = '/data/ad5x/kiln-update/restart-moonraker'

def printer_id(device_file=DEVICE_FILE):
    """The printer's Kiln OS id. Without a usable device file it is the
    AD5X, as for Kiln's own plugin manager."""
    try:
        with open(device_file) as f:
            name = json.load(f).get('id')
    except (OSError, ValueError, AttributeError):
        return DEFAULT_PRINTER
    return name if isinstance(name, str) and name else DEFAULT_PRINTER


def _git(args, cwd=None, timeout=GIT_TIMEOUT):
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    env.setdefault('HOME', '/home/klipper')
    try:
        r = subprocess.run(['git'] + args, cwd=cwd, env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return r.returncode, r.stdout.decode('utf-8', 'replace').strip()


def sync_afc_checkout(afc_dir, commit_file=AFC_COMMIT_FILE, repo=AFC_REPO):
    """Clone AFC into afc_dir if it isn't there and check out the commit in
    commit_file (fetching it when it's new). Returns what changed, or None.
    Raises RuntimeError when git fails."""
    with open(commit_file) as f:
        want = f.read().strip().lower()
    if not re.match(r'^[0-9a-f]{7,40}$', want):
        raise RuntimeError("%s holds no commit" % commit_file)
    if not os.path.exists(os.path.join(afc_dir, '.git')):
        # AFC is a git submodule of this plugin: fetch it the git way when
        # the plugin was cloned without --recurse-submodules (a .git file
        # then points into the plugin's .git/modules), else clone it here
        parent = os.path.dirname(os.path.abspath(afc_dir))
        rc = 1
        if os.path.isfile(os.path.join(parent, '.gitmodules')):
            rc, out = _git(['submodule', 'update', '--init', '--quiet', '--',
                            os.path.basename(afc_dir)], cwd=parent)
        if rc:
            rc, out = _git(['clone', '--quiet', repo, afc_dir])
            if rc:
                raise RuntimeError("git clone %s failed: %s"
                                   % (repo, out[-300:]))
        before = None
    else:
        # Older installs cloned AFC from ArmoredTurtle/; it lives at
        # AFCProject/ now (GitHub redirects, but fetch from the real place)
        rc, url = _git(['remote', 'get-url', 'origin'], cwd=afc_dir, timeout=30)
        if rc == 0 and url != repo:
            _git(['remote', 'set-url', 'origin', repo], cwd=afc_dir, timeout=30)
        rc, before = _git(['rev-parse', 'HEAD'], cwd=afc_dir, timeout=30)
        if rc == 0 and before.lower().startswith(want):
            return None
    rc, out = _git(['checkout', '--quiet', want], cwd=afc_dir, timeout=60)
    if rc:
        # A commit newer than the checkout
        rc, out = _git(['fetch', '--quiet', 'origin'], cwd=afc_dir)
        if rc:
            raise RuntimeError("git fetch failed: %s" % (out[-300:],))
        rc, out = _git(['checkout', '--quiet', want], cwd=afc_dir, timeout=60)
        if rc:
            raise RuntimeError("git checkout %s failed: %s"
                               % (want[:7], out[-300:]))
    return "AFC %s -> %s" % ((before or 'new')[:7], want[:7])


# The plugin's default branch moved from master to main (v0.2.1). Moonraker
# (primary_branch: main in moonraker.conf) only accepts the checkout once
# its branch is main, so an install still on master is moved over at
# Klipper start: same commit, the local branch renamed and set to track
# origin/main, then Kiln restarts Moonraker so it reads the new setting.
# GitHub's master stays frozen at v0.2.1 so late updaters still arrive here.
OLD_BRANCH = 'master'
NEW_BRANCH = 'main'


def move_to_main(plugin_dir=PLUGIN_DIR,
                 restart_file=MOONRAKER_RESTART_FILE):
    """Renames the plugin checkout's branch master to main. Returns what
    changed, or None. Never raises: Klipper must start either way."""
    if not os.path.isdir(os.path.dirname(restart_file)):
        return None              # not on Kiln (a dev machine, the tests)
    if not os.path.exists(os.path.join(plugin_dir, '.git')):
        return None
    rc, cur = _git(['symbolic-ref', '--short', '-q', 'HEAD'],
                   cwd=plugin_dir, timeout=30)
    if rc or cur != OLD_BRANCH:
        return None              # main already, kiln-v0, detached: leave it
    rc, _ = _git(['rev-parse', '--verify', '-q', 'refs/heads/' + NEW_BRANCH],
                 cwd=plugin_dir, timeout=30)
    if rc == 0:
        logging.warning("afc_kiln: %s has both %s and %s; left on %s",
                        plugin_dir, OLD_BRANCH, NEW_BRANCH, OLD_BRANCH)
        return None
    rc, out = _git(['branch', '-m', OLD_BRANCH, NEW_BRANCH],
                   cwd=plugin_dir, timeout=30)
    if rc:
        logging.warning("afc_kiln: can't rename branch %s to %s: %s",
                        OLD_BRANCH, NEW_BRANCH, out[-300:])
        return None
    _git(['config', 'branch.%s.remote' % NEW_BRANCH, 'origin'],
         cwd=plugin_dir, timeout=30)
    _git(['config', 'branch.%s.merge' % NEW_BRANCH,
          'refs/heads/' + NEW_BRANCH], cwd=plugin_dir, timeout=30)
    # Best effort: Moonraker fetches origin itself at its next refresh
    rc, out = _git(['fetch', '--quiet', 'origin',
                    '+refs/heads/%s:refs/remotes/origin/%s'
                    % (NEW_BRANCH, NEW_BRANCH)], cwd=plugin_dir, timeout=60)
    if rc:
        logging.info("afc_kiln: fetch origin/%s failed (later then): %s",
                     NEW_BRANCH, out[-300:])
    try:
        with open(restart_file, 'w') as f:
            f.write('afc: branch %s -> %s\n' % (OLD_BRANCH, NEW_BRANCH))
    except OSError as e:
        logging.info("afc_kiln: %s: %s", restart_file, e)
    return "plugin branch %s -> %s" % (OLD_BRANCH, NEW_BRANCH)


def _add_paths(afc_dir):
    import extras
    dirs = [UNIT_DIR, os.path.join(afc_dir, 'extras')]
    for d in dirs:
        if d not in extras.__path__:
            extras.__path__.append(d)
    return dirs


def _add_afc_lib(afc_dir):
    """Newer AFC has part of its code in a Python package, lib/src/afc_lib.
    It has no dependencies, so its folder on sys.path is enough. Returns
    whether this AFC has one."""
    lib = os.path.join(afc_dir, 'lib', 'src')
    if not os.path.isfile(os.path.join(lib, 'afc_lib', '__init__.py')):
        return False
    # In front, also when an earlier start used another afc_path
    if lib in sys.path:
        sys.path.remove(lib)
    sys.path.insert(0, lib)
    return True


def _forget_modules(dirs):
    """Drop AFC's modules (AFC_IFS and afc_lib too) that an earlier Klipper
    start in this process imported, so RESTART loads the files on disk:
    Klipper keeps imported modules across RESTART, and Kiln's Moonraker
    can't restart the Klipper service after an update (provider: none).
    Returns the names."""
    names = set()
    for d in dirs:
        try:
            names.update(fn[:-3] for fn in os.listdir(d) if fn.endswith('.py'))
        except OSError:
            pass
    gone = [n for n in names
            if sys.modules.pop('extras.' + n, None) is not None]
    for n in list(sys.modules):
        if n.split('.')[0] == 'afc_lib':
            del sys.modules[n]
            gone.append(n)
    return sorted(gone)


class KilnAFC:
    def __init__(self, config):
        self.printer = printer = config.get_printer()
        try:
            note = move_to_main()
        except Exception:
            logging.exception("afc_kiln: branch move")
            note = None
        if note:
            logging.info("afc_kiln: %s; Moonraker restarts", note)
        self.printer_id = printer_id()
        part = PRINTER_PARTS.get(self.printer_id)
        if part is None:
            raise config.error(
                "afc_kiln: this plugin doesn't support this printer (%s) yet. "
                "Run DISABLE_PLUGIN NAME=afc" % (self.printer_id,))
        self.part = importlib.import_module('extras.' + part).load_part(self)
        self.part.prepare(config)
        afc_path = config.get('afc_path', None)
        self.afc_dir = afc_path or DEFAULT_AFC_DIR
        if afc_path is None:
            # The plugin's own checkout follows AFC_COMMIT (an afc_path of
            # your own is left as it is)
            try:
                note = sync_afc_checkout(self.afc_dir)
            except (OSError, RuntimeError) as e:
                raise config.error(
                    "afc_kiln: can't bring AFC to the commit in AFC_COMMIT: "
                    "%s. Check the network, then restart Klipper "
                    "(/etc/init.d/S61klipper restart)." % (e,))
            if note:
                logging.info("afc_kiln: %s", note)
        if not os.path.isfile(os.path.join(self.afc_dir, 'extras', 'AFC.py')):
            raise config.error(
                "afc_kiln: no AFC checkout at %s. Run install.sh in the "
                "plugin folder (it clones AFC-Klipper-Add-On)." % self.afc_dir)
        self.dirs = _add_paths(self.afc_dir)
        _add_afc_lib(self.afc_dir)
        reloaded = _forget_modules(self.dirs)
        if reloaded:
            logging.info("afc_kiln: reloading %d AFC modules", len(reloaded))
        self.part.modules_ready()
        self._prepare_varfile(config)
        # Sections the printer's part took out of the config
        self.dropped = self.part.adapt_config(config)
        self._orig_load_object = printer.load_object
        printer.load_object = self.load_object
        loader = getattr(self._orig_load_object, '__self__', None)
        if self.dropped and hasattr(loader, '_load_object'):
            # Kiln's plugin manager (ad5x_plugins) is going through its list
            # of the plugins' sections, made before adapt_config, and calls
            # its own method: it would create the dropped ones
            loader._load_object = self.load_object
        # The tool change that failed in this print: (tool, lane name)
        self.failed_change = None
        printer.register_event_handler('klippy:connect', self._connect)
        # SDCARD_PRINT_FILE sends it: another print
        printer.register_event_handler('virtual_sdcard:reset_file',
                                       self._forget_failed_change)
        logging.info("afc_kiln: AFC modules from %s", ", ".join(self.dirs))
        self.part.load_first(config)

    def _connect(self):
        self.afc = self.printer.lookup_object('AFC', None)
        if self.afc is not None:
            self._afc_restore_pos = self.afc.restore_pos
            self.afc.restore_pos = self._restore_pos
            self._afc_change_tool = self.afc.CHANGE_TOOL
            self.afc.CHANGE_TOOL = self._change_tool
            # PREP makes this the RESUME command
            self._afc_resume = self.afc.error.cmd_AFC_RESUME
            self.afc.error.cmd_AFC_RESUME = self._resume

    def _forget_failed_change(self):
        self.failed_change = None

    def _change_tool(self, cur_lane, *args, **kwargs):
        """AFC's CHANGE_TOOL, remembering a change the print asked for that
        didn't bring its lane into the toolhead."""
        function = self.afc.function
        from_print = function.in_print() and not function.is_paused()
        try:
            return self._afc_change_tool(cur_lane, *args, **kwargs)
        finally:
            if from_print:
                self.failed_change = (
                    None if self.afc.current == cur_lane.name else
                    (getattr(cur_lane, 'current_map', None), cur_lane.name))

    def _in_toolhead(self, name):
        """After an error AFC doesn't follow the IFS until RESUME, so a slot
        loaded with Kiln's own command or screen is only in Kiln's status."""
        if self.afc.current == name:
            return True
        unit = getattr(self.afc.lanes.get(name), 'unit_obj', None)
        slot = getattr(unit, 'slots_by_lane', {}).get(name)
        return bool(slot) and unit.status().get('head_slot') == slot

    def _resume(self, gcmd):
        """AFC's RESUME clears the error and goes on with whatever is in the
        toolhead. After a failed change that is the old lane, maybe cut
        already, so refuse until the lane the print asked for is loaded (or
        the lane its tool is mapped to by now)."""
        if (self.failed_change is not None and self.afc.function.is_paused()
                and not gcmd.get_int('FORCE', 0)):
            tool, name = self.failed_change
            want = self.afc.tool_cmds.get(tool) or name
            if not self._in_toolhead(want):
                raise gcmd.error(
                    "RESUME: the change to %s failed, it is not in the "
                    "toolhead. Load it first: CHANGE_TOOL LANE=%s, then "
                    "RESUME. To print on without it: RESUME FORCE=1"
                    % (want, want))
        self._afc_resume(gcmd)
        self.failed_change = None

    def _restore_pos(self, move_z_first=True):
        """AFC goes back to the print after every tool change, also after one
        made while the print is paused. The nozzle would leave the purge box
        at print height, cross the print and wait on it, and RESUME would
        have no position left and go on in M82, almost without filament.
        Keep the position for RESUME, which AFC restores once the print is
        no longer paused. (Newer AFC does this itself.)"""
        if self.afc.function.is_paused():
            if self.afc.current_state != 'Error':
                self.afc.current_state = type(self.afc.current_state).IDLE
            return
        self._afc_restore_pos(move_z_first)

    def _prepare_varfile(self, config):
        # AFC's PREP stops with "AFC.var.unit file not found" on a first
        # start; install-afc.sh would have created its folder and file.
        if not config.has_section('AFC'):
            return
        var = config.getsection('AFC').get('VarFile', None, note_valid=False)
        if not var:
            return
        try:
            os.makedirs(os.path.dirname(var), exist_ok=True)
            unit = var + '.unit'
            if not os.path.exists(unit):
                with open(unit, 'w') as f:
                    f.write('{}')
        except OSError as e:
            logging.warning("afc_kiln: can't prepare %s: %s", var, e)

    def _module_file(self, name):
        for d in self.dirs:
            if os.path.isfile(os.path.join(d, name + '.py')):
                return True
        return False

    def load_object(self, config, section, *default):
        objects = self.printer.objects
        if section in objects:
            return objects[section]
        if section in self.dropped:
            # Klipper's section list was made before adapt_config
            return None
        parts = section.split()
        if not parts or not self._module_file(parts[0]):
            return self._orig_load_object(config, section, *default)
        mod = importlib.import_module('extras.' + parts[0])
        init = getattr(mod, 'load_config_prefix' if len(parts) > 1
                       else 'load_config', None)
        if init is None:
            if default:
                return default[0]
            raise config.error("Unable to load module '%s'" % (section,))
        objects[section] = init(config.getsection(section))
        return objects[section]

    def get_status(self, eventtime):
        return {'afc_path': self.afc_dir, 'printer': self.printer_id}


# Kiln OS 1.0 keeps kiln_ names for itself (v0.1.0-rc1 on), so this plugin's
# sections were renamed. A user config still naming the old ones is fixed
# here at the first start that sees them: the old options are used for this
# start, the section headers in the config folder's .cfg files are renamed
# (a .before-rename copy of each changed file is kept), and a red console
# line plus a warning in Fluidd/Mainsail ask for a reboot.
LEGACY_PLUGIN = 'KILN_AFC'
LEGACY_SECTIONS = {'kiln_afc': 'afc_kiln'}


def _renamed(section):
    """The new name for an old section name ("kiln_x" or "kiln_x name"),
    None for any other section."""
    head, _, rest = section.strip().partition(' ')
    new = LEGACY_SECTIONS.get(head.lower())
    if new is None:
        return None
    rest = rest.strip()
    return new + (' ' + rest if rest else '')


def _rename_in_files(cfg_file):
    """Renames the old section headers in the .cfg files of cfg_file's
    folder (and below; links to folders are not followed). Returns the
    changed files (relative paths) and the errors."""
    import os, re, shutil
    olds = sorted(LEGACY_SECTIONS, key=len, reverse=True)
    pat = re.compile(r'^(\s*(?:#\*#\s*)?\[\s*)(%s)((?:\s+[^\]]*?)?)(\s*\])'
                     % '|'.join(map(re.escape, olds)), re.I | re.M)
    def sub(m):
        return m.group(1) + LEGACY_SECTIONS[m.group(2).lower()] + m.group(3) + m.group(4)
    root = os.path.dirname(os.path.abspath(cfg_file))
    changed, errors = [], []
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        for name in files:
            if not name.endswith('.cfg'):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, encoding='utf-8', errors='surrogateescape',
                          newline='') as f:
                    text = f.read()
                new_text = pat.sub(sub, text)
                if new_text == text:
                    continue
                backup = path + '.before-rename'
                if not os.path.exists(backup):
                    shutil.copy2(path, backup)
                tmp = path + '.renaming'
                with open(tmp, 'w', encoding='utf-8', errors='surrogateescape',
                          newline='') as f:
                    f.write(new_text)
                shutil.copymode(path, tmp)
                os.replace(tmp, path)
                changed.append(os.path.relpath(path, root))
            except OSError as e:
                errors.append("%s: %s" % (path, e))
    return changed, errors


def migrate_legacy_sections(config):
    import logging
    fc = config.fileconfig
    found = [(s, _renamed(s)) for s in fc.sections() if _renamed(s)]
    if not found:
        return
    printer = config.get_printer()
    me = config.get_name().lower()
    for old, new in found:
        legacy = config.getsection(old)
        options = fc.options(old)
        for opt in options:
            if new.lower() == me:
                fc.set(config.get_name(), opt, fc.get(old, opt))
            legacy.get(opt)  # marks it used: no "not a valid section" stop
        if not options:
            config.access_tracking[(old.lower(), '__renamed__')] = 1
    pairs = ", ".join("[%s] \u2192 [%s]" % p for p in found)
    try:
        cfg_file = printer.get_start_args().get('config_file')
    except Exception:
        cfg_file = None
    changed, errors = _rename_in_files(cfg_file) if cfg_file else ([], [])
    if changed and not errors:
        msg = ("\u26a0\ufe0f\U0001f6a8 %s: Kiln OS 1.0 keeps kiln_ names for "
               "itself, so these sections were RENAMED in %s: %s. REBOOT the "
               "printer now (or RESTART Klipper) to use the new names. "
               "\U0001f6a8\u26a0\ufe0f" % (LEGACY_PLUGIN, ", ".join(changed), pairs))
    else:
        msg = ("\u26a0\ufe0f\U0001f6a8 %s: Kiln OS 1.0 keeps kiln_ names for "
               "itself. Rename these sections in your config BY HAND: %s, then "
               "REBOOT the printer (or RESTART Klipper).%s \U0001f6a8\u26a0\ufe0f"
               % (LEGACY_PLUGIN, pairs,
                  (" Could not change: " + "; ".join(errors)) if errors else ""))
    logging.warning(msg)
    try:
        printer.lookup_object('configfile').runtime_warning(msg)
    except Exception:
        pass
    def say(eventtime):
        try:
            printer.lookup_object('gcode').respond_raw('!! ' + msg)
        except Exception:
            logging.exception("%s: rename notice", LEGACY_PLUGIN)
        return printer.get_reactor().NEVER
    def ready():
        # Moonraker subscribes to the console a little after klippy:ready, so
        # a line sent at once only reaches klippy.log: send it twice, later
        reactor = printer.get_reactor()
        now = reactor.monotonic()
        for delay in (15., 60.):
            reactor.register_timer(say, now + delay)
    try:
        printer.register_event_handler('klippy:ready', ready)
    except Exception:
        pass


def load_config(config):
    migrate_legacy_sections(config)
    return KilnAFC(config)
