# afc-kiln

> **Parts:** the printers, boards, readers and other gear that go with this project are listed at [projects.die-hard.net/gear](https://projects.die-hard.net/gear) (Amazon affiliate links).

[AFC-Klipper-Add-On](https://github.com/AFCProject/AFC-Klipper-Add-On) (the AFC Project)
on Kiln OS. One plugin for two printers:

| Printer | What AFC manages | State |
|---|---|---|
| Flashforge AD5X | The IFS as an AFC unit | Testing release: running on one AD5X since 2026-11-08 (idle changes, two-color prints, Spoolman) |
| [Snapmaker U1](#snapmaker-u1-experimental) | The four heads as AFC lanes | **Experimental**: tested on one U1 on 2026-12-28. Kiln OS for the U1 is itself still being ported |

Reports welcome in [Issues](https://github.com/DIEHARDave/afc-kiln/issues).
Replaces [KILN_AFCLite](https://github.com/DIEHARDave/KILN_AFCLite):
enabling this plugin disables and deletes afclite ([below](#coming-from-afclite)).

On the AD5X, AFC owns the tool changes (T0-T3, `CHANGE_TOOL`, `TOOL_UNLOAD`,
`LANE_UNLOAD`, runout lanes, stats, the AFC panels). Kiln's IFS commands do
the filament work: `IFS_LOAD`, `IFS_UNLOAD`, `IFS_SWAP` (mid-print changes),
`IFS_EJECT`. Lane material and color stay in step with Kiln's
`ifs_materials` both ways, lane spools with Kiln's spoolman plugin
([Spoolman](#spoolman)).

How it fits together and what could move into AFC or Kiln:
[docs/findings.md](docs/findings.md).

## Install

Over SSH as root, with the printer idle:

```sh
cd /data/ad5x/plugins
su -s /bin/sh klipper -c "git clone --recurse-submodules https://github.com/DIEHARDave/afc-kiln afc"
```

Needs Kiln OS v1.3.0 or later (plugin API 1.22, `"requires_os": "1.22"`).
**On an older Kiln OS, Kiln skips this version: AFC is off and Klipper shows
a warning.** Update Kiln OS first. To stay on Kiln OS v1.0 to v1.2, stay on
v0.4.1 of this plugin (`git checkout v0.4.1` in its folder, as the klipper
user); on Kiln v0.0.x use the `kiln-v0` branch, v0.1.10. Kiln loads
AFC's modules from the plugin's `module_dirs`. AFC (the AFC Project's
repository, about 16 MB) is a git submodule at the tested commit, the one
in `AFC_COMMIT`.

Then `ENABLE_PLUGIN NAME=afc` in the console. Klipper restarts. If AFC
isn't there yet (cloned without `--recurse-submodules`), the plugin
fetches the submodule at that first start, so it takes a little longer;
`UPDATE_PLUGIN NAME=afc` fetches it too. A tool load
or unload homes the printer first when it isn't homed (AFC's `auto_home`;
set `auto_home: False` under `[AFC]` in local.cfg to get AFC's "Please
home printer" error instead).

On a Snapmaker U1, see [its own section](#snapmaker-u1-experimental) too.

## Updates

Best: `UPDATE_PLUGIN NAME=afc` in the console (or Update under Settings >
Plugins on the touch screen). Kiln pulls the plugin, brings the AFC
submodule to the release's commit and restarts Klipper, so no network is
needed at that start.

Mainsail or Fluidd, Software Updates, entry **afc-kiln** (release tags
only), works too, but Moonraker's update manager doesn't update git
submodules: run `RESTART` afterwards with the printer idle. At that start
the plugin loads its new code, moves its AFC checkout to the release's
`AFC_COMMIT` (fetching it, so the printer needs the network then) and
reloads AFC.

By hand: `git pull` in `/data/ad5x/plugins/afc` as the klipper user, then
`RESTART`.

An `afc_path:` in `[afc_kiln]` points the plugin at an AFC checkout of your
own; that one is left as it is.

Don't run AFC's `install-afc.sh` on Kiln: Klipper is read-only there, and
this plugin does its job (module paths, config).

Newer AFC versions keep part of their code in a Python package, `afc_lib`,
which AFC's own installer adds to Klipper's Python. Here it comes with the
AFC checkout, and the plugin makes it known to Klipper.

### Coming from AFCLite

Both plugins make the AFC object and `CHANGE_TOOL`, so they can't run
together. When KILN_AFC starts and finds afclite, it removes it:

- drops afclite from `plugins.cfg` and its update entry from
  `moonraker-plugins.conf` (Moonraker restarts),
- deletes `/data/ad5x/plugins/afclite`,
- if afclite was still enabled, stops this start with a message and
  restarts Klipper by itself 2 s later, without afclite.

Lane spools carry over: a lane AFC has no spool for takes the spool of
Kiln's spoolman slot, else the one afclite kept (`kiln_afclite_spool_*` in
save_variables; those variables stay). Lane names change from E0-E3 to
lane1-lane4: restart HelixScreen once (`/etc/init.d/S70helixscreen restart`)
so it drops the old names.

## Renamed for Kiln OS 1.0

This repository was `KILN_AFC` until 2026-11-15; old links and clones keep
working (GitHub redirects them), and Moonraker switches an installed
copy to the new address by itself at its next update check.

Since v0.1.0-rc1, Kiln OS keeps names that start with `kiln_` or
`ad5x_` for itself and refuses plugins that use them. This plugin's
Klipper section and status object are now `afc_kiln` (was `kiln_afc`),
and its Software Updates entry is `afc-kiln` (was `kiln-afc`).

Nothing to do by hand: at the first start after the update, the plugin
renames `[kiln_afc]` in your config files (the `.cfg` files in the
config folder; a `.before-rename` copy of each changed file is kept),
uses the old settings for that start, and shows a red ⚠️🚨 line in the
console and a warning in Fluidd/Mainsail. Reboot the printer (or
`RESTART` Klipper) when you see it. If a file can't be changed, the
message says to rename the section by hand. Macros or dashboards that
read `printer.kiln_afc` need `printer.afc_kiln`.

## Snapmaker U1 (experimental)

Each head with its side feeder is an AFC lane, `e0` to `e3` for `T0` to `T3`.
The U1's own feeder and macros do the loads, unloads and head changes. AFC adds
its panels in Mainsail, Fluidd and HelixScreen, a Spoolman spool per head, and a
runout lane, so another head can take over. It adds no colors.

**Install:**

1. Install the plugin as [above](#install). Kiln's plugin list offers it for the
   AD5X only, so clone it.
2. With [LaneTag for Klipper](https://github.com/DIEHARDave/lanetag-klipper),
   update that to v0.19.0 or later first. Older versions don't know AFC on the
   U1 and keep the heads' spools to themselves.
3. `ENABLE_PLUGIN NAME=afc`.
4. Restart every HelixScreen once: the one on the printer
   (`/etc/init.d/S70helixscreen restart`) and any on a computer that shows this
   printer. Then `RESTART` Klipper. A HelixScreen that was already running
   doesn't notice AFC and overwrites the lane data that OrcaSlicer reads.

**Loading:** `TOOL_LOAD LANE=e0` and `TOOL_UNLOAD LANE=e0`, the AFC panels, or
the U1's own load and unload. AFC notices the U1's.

**Filament map:** a map sent with the print (Snapmaker Orca) counts for that
print. AFC's own map comes back afterwards.

**Runout:** when the spool runs out, AFC says that the feeder ran empty and the
print goes on with the filament left in the tube, which can take several
minutes. When the end reaches the head:

- with a runout lane set (`SET_RUNOUT LANE=e0 RUNOUT=e1`), that head takes over;
- without one, the print pauses. Push new filament into the same feeder, then
  `TOOL_LOAD LANE=e0` and `RESUME`. The tube stays on.

Don't push new filament in before the pause: the U1 refuses it while the head
still sees the old one.

**Spools:** LaneTag puts the spool from a tag on the head's lane. Without
LaneTag, set it in an AFC panel or with `SET_SPOOL_ID`. AFC refuses a spool
that has no remaining weight in Spoolman.

**Known:** AFC goes on showing the runout message after the print has resumed.
It means nothing then; `AFC_CLEAR_MESSAGE` removes it.

**Remove:** `DISABLE_PLUGIN NAME=afc`, then restart every HelixScreen as above.
Klipper's settings and commands are then the same as before. The plugin's folder
and `config/AFC/AFC.var.unit` stay; `REMOVE_PLUGIN NAME=afc` deletes the folder.

Not tested on a real U1: another head taking over at a runout, and a tool change
that fails in a print. Both pass on a simulated U1.

## Options

These are for the AD5X. `[AFC_IFS IFS]` in local.cfg. `afc_ifs/AFC_IFS.py` is the shared IFS unit for Kiln OS and Zmod (Kiln and Zmod backends), proposed for AFC itself; until AFC ships it, this plugin carries a copy.

| Option | Default | |
|---|---|---|
| `use_swap` | True | Mid-print changes as one `IFS_SWAP` |
| `tail_runout` | True | When the slot of the lane in the toolhead runs empty in a print, keep printing until the strand's end passes the toolhead sensor, then run AFC's runout: infinite spool to the lane's runout lane (one `IFS_SWAP`, no cut or retract of the tail, Kiln's tool map follows), else AFC's runout pause. The IFS can't pull back a tail that has left its slot, as on Zmod. False: change at once, from the slot sensor |
| `auto_runout` | True | On a runout with no ready runout lane, change to a loaded lane with the same filament, chosen from Kiln's auto-refill backups (its `MATCH=` setting). Kiln's own auto-refill swap is skipped while this is on (see [Runout and endless spool](#runout-and-endless-spool)) |
| `print_eject` | True | Eject (`LANE_UNLOAD`) a lane that is not in the toolhead during a print. AFC refuses ejects while printing; the unit runs Kiln's eject beside the print, so the print does not wait for it (plain `IFS_EJECT` holds the print until it ends). Serial-mode IFS only; on MCU mode (IFS Jacker) AFC's refusal stays. A tool still mapped to the ejected lane pauses the print when it comes up |
| `afc_heats` | False | Let AFC pre-heat before loads (Kiln heats anyway) |
| `sync_materials` | True | Sync lane material/color with `ifs_materials` |
| `sync_spools` | True | Sync lane Spoolman spools with Kiln's spoolman plugin (below) |
| `sync_map` | True | Route `T<n>` to the lane of the slot Kiln maps tool n to (`ifs.tool_map`); the old name `follow_tool_map` still works |
| `poll_interval` | 1.0 | Seconds between IFS reads |
| `stable_polls` | 3 | Reads a slot change must hold |
| `empty_polls` | 3 | Reads before an emptied slot counts |
| `firmware` | auto | `auto`, `kiln` or `zmod` (the unit also runs on Zmod) |
| `head_sensor` | `adc_filament_sensor toolhead` | Toolhead sensor object |
| `load_cmd`, `unload_cmd`, `swap_cmd`, `eject_cmd` | `IFS_LOAD SLOT={slot}`, ... | Commands per move |

## Runout and endless spool

This is the AD5X; for the U1 see [its section](#snapmaker-u1-experimental).

AFC and Kiln both have an endless-spool feature; with this plugin AFC does the change and Kiln's stays out of it.

- **When:** the IFS can't pull back a strand whose end has left its slot (the same holds on Zmod), so when the lane in the toolhead runs empty, the print goes on until the strand's end passes the toolhead sensor. Then one `IFS_SWAP` loads the next lane: no cut, no retract of the old strand (`tail_runout`).
- **Which lane:** a runout lane set on the lane (`SET_RUNOUT LANE=lane1 RUNOUT=lane3`, or the AFC panel) wins when that lane is loaded. Otherwise, with `auto_runout` (on by default), any loaded lane with the same filament: the backups Kiln lists for the slot, matched by Kiln's setting `IFS_AUTO_REFILL MATCH=exact|similar|any`. No setup per print. With neither, the print pauses for a reload.
- **Kiln's auto-refill:** while `auto_runout` is on, Kiln's own refill swap is skipped (it would swap as soon as the slot reads empty, and the tail can't be pulled back then). Its `IFS_AUTO_REFILL ENABLE=` switch doesn't matter to AFC; only `MATCH=` is used. Set `auto_runout: False` in `[AFC_IFS IFS]` to use only AFC runout lanes; Kiln's refill then runs as on a printer without AFC, and both may act on the same runout, so keep `IFS_AUTO_REFILL ENABLE=0` then.
- After the change, the empty lane's tools move to the new lane, in AFC and in Kiln's tool map.

## Loading a lane while paused

When you load a lane while the print is paused, the head goes back to the
purge box and AFC keeps the saved position for `RESUME`. Without this change
to AFC, it goes back to the print after the load. The hot nozzle waits on the
part, and `RESUME` prints on almost without filament.

## After a failed tool change

When a tool change fails in a print, the print pauses. `RESUME` is refused
until the lane the print asked for is in the toolhead: without this change to
AFC, it would print on with the old lane, which may be cut already.

1. Fix the cause (a jam, a stuck lane).
2. Load the lane: `CHANGE_TOOL LANE=<lane>`, or Kiln's own load. The message
   from `RESUME` names it.
3. `RESUME`.

To use another lane instead, give it the print's tool first
(`SET_MAP LANE=lane1 MAP=T2`) and load it. `RESUME FORCE=1` goes on with
whatever is in the toolhead.

## Spoolman

AFC keeps a Spoolman spool per lane (`SET_SPOOL_ID`, the AFC panels,
[LaneTag for Klipper](https://github.com/DIEHARDave/lanetag-klipper) tag scans) and makes it
Moonraker's active spool on each tool load, so usage is logged against
it. Kiln's optional spoolman plugin (`[spoolman_slots]`) does the same per
IFS slot on every IFS load. With `sync_spools`, the two stay in step: AFC's
spools win when Klipper starts, and later a spool set on either side
(`SET_SPOOL_ID` or `SPOOLMAN_SET_SLOT`) is copied to the other, so both
always pick the same active spool. A spool set on a slot while another
lane has it moves off that lane. If AFC refuses a spool (one Spoolman has
as empty, unless `[AFC] disable_weight_check`), the plugin's slot follows
AFC again.

Neither is needed for tracking itself: that is Moonraker's `[spoolman]`
in moonraker.conf.

## Another AFC unit instead of the IFS (experimental)

AFC can also drive a unit of its own in place of the IFS: a BoxTurtle
(AFC-Lite or AFC-Pro board), NightOwl, QuattroBox, HTLF, ViViD and so on.
AFC then moves the filament itself; `afc_ifs/AFC_FF.py` turns the AD5X's
analog head sensor into AFC's toolhead sensor (and switches off Kiln's
toolhead runout sensor, AFC handles runout), and Kiln's moves cut, park,
purge and brush at the purge box.

1. Connect the unit's board over USB and flash it with Klipper firmware built
   from Kiln's Klipper commit (kiln-os `buildroot/package/klipper/klipper.mk`).
2. Copy `afc_unit.example.cfg` from this plugin to
   `/home/klipper/printer_data/config/AFC/afc_unit.cfg` and add the unit at
   its end: its `[mcu]` (`serial: /dev/serial/by-id/usb-Klipper_...`) and
   its unit, hub and lane sections, from AFC's `templates/` and
   `config/mcu/` in `/data/ad5x/plugins/afc/AFC-Klipper-Add-On`.
3. `RESTART`. `printers/ifs.cfg` includes that file; its `[AFC_FF]` section makes
   the plugin leave out its IFS unit sections. Delete the file and `RESTART`
   to go back to the IFS.
4. Measure `tool_stn` and `tool_stn_unload` (head sensor to nozzle) and set
   them under `[AFC_extruder extruder]` in that file.

Tested in an emulator only (a simulated BoxTurtle), not with a real unit yet.

## How the plugin is laid out

What every printer needs is kept apart from what one printer needs:

| | Every printer | AD5X | Snapmaker U1 |
|---|---|---|---|
| Settings | `plugin.cfg` | `printers/ifs.cfg` | `printers/u1.cfg` |
| Code | `extras/afc_kiln.py` | `extras/afc_kiln_ifs.py`, `afc_ifs/` | `extras/afc_kiln_u1.py` |

Kiln includes the file in `printers/` that fits the printer (`parts` in
`plugin.json`). On a printer without a part the plugin stops with a message.

## Tests

```sh
python3 tests/emu_kiln_afc.py --klipper ~/kiln-klipper \
    --afc ~/AFC-Klipper-Add-On --emu ~/KILN_IFSJacker/emulator \
    --python ~/klippy-test-env/bin/python
```

With `--kiln ~/kiln-os` (a kiln-os checkout, v1.3.0 or later) Kiln's own plugin
manager loads the plugin in that test, as on a printer.

`tests/emu_kiln_pause.py` takes the same options, without `--kiln`. It loads lanes while a print
is paused and after a tool change that failed, with Kiln's own pause and resume macros, and checks every move.

`python3 tests/emu_kiln_ff_unit.py` runs the plugin with another AFC unit
(an emulated BoxTurtle, `Zmod_Emulator/klipper/ff_unit_sim.py` from the
workspace, `--sim`) and Kiln's `ifs.py` and `adc_filament_sensor.py` from a
kiln-os checkout (`--kiln`); see its `--help`.

`python3 tests/test_bootstrap.py` checks the afclite removal and the AFC
checkout following `AFC_COMMIT` on their own (no Klipper).

`tests/emu_kiln_u1.py` runs one scenario (load, runout, filament map, ...) on
Kiln's Snapmaker U1 in kiln-sim; the text at its top says what it needs.
`tests/emu_kiln_u1_spools.py` does the same for tagged spools, with LaneTag for
Klipper, a real Moonraker and a Spoolman of its own.
`python3 tests/test_u1.py` checks the U1 part without Klipper, and that
`printers/u1.cfg` still matches the pinned AFC.

`KILN_EMU_WORK` (work folder) and `KILN_EMU_PORT` let `emu_kiln_afc.py` and
`emu_kiln_pause.py` run side by side, each with its own `--klipper` copy.

Linux (WSL works). Uses Kiln's `ifs.py` from `tests/kiln_files` and
KILN_IFSJacker's `fake_ifs.py` and `kiln_test_probe.py`.

GPLv3, like Klipper and AFC.
