# Plan: one afc-kiln plugin for every Kiln OS printer

Status: 2026-12-28. Phases 1 to 4 are done: the AD5X part is separate (released
in v0.4.2), and the U1 part works on the simulator and on a real U1 (see "Found
on the real U1"). Phase 5, the release, is prepared but not pushed.

## Goal

One plugin, `afc`, from this repository, on every Kiln OS printer where AFC
makes sense. The owner installs the same plugin everywhere and it loads the
part that fits the printer. The Snapmaker U1 is the first new printer.

**Recommendation:** extend this plugin instead of starting a second one. Kiln's
plugin API already has what is needed, and most of the code here (loading AFC
on a read-only Klipper, pinning its version, the paused-load guard) has nothing
to do with the AD5X.

## Which printers

| Printer | What AFC manages | State |
|---|---|---|
| AD5X | The IFS as an AFC unit, or another AFC unit through `AFC_FF` | Released (v0.4.2) |
| Snapmaker U1 | The four heads and their side feeders, as standalone AFC lanes | First new printer |
| FLSUN T1, V400 | An added AFC unit (BoxTurtle, NightOwl, ...). Without one there is nothing to manage | Second; the T1 code exists in deltakit-afc |
| Creator 5 | The four tools as standalone lanes | Later; its tool change and filament handling in Kiln are still in progress |
| Neptune 4 Max | An added AFC unit | Only if someone asks |
| AD5M | Nothing | Left out (decided 2026-12-27; too little memory) |

The Sovol M1D stays with hydrakit-afc: it runs HydraKit, not Kiln OS.

## How it fits together

```
plugin.json        which printers, which config part for each
plugin.cfg         common to all: [afc_kiln], [AFC_prep], the welcome macro
printers/
  ifs.cfg          AD5X: today's IFS unit and AFC settings
  u1.cfg           U1: four heads, AFC's U1 macros, U1 settings
  flsun.cfg        T1 and V400: common settings for an added unit
extras/
  afc_kiln.py      the core (below)
  afc_kiln_ifs.py  the AD5X part
  afc_kiln_u1.py   the U1 part
  afc_kiln_flsun.py  the T1/V400 part
afc_ifs/           unchanged: AFC_IFS.py, AFC_FF.py
```

**The core** is today's `afc_kiln.py` without its IFS-only steps: module
folders, `afc_lib`, the AFC version pin, forgetting modules on RESTART,
creating AFC's variable file, and the paused-load guard. Teaching AFC the `IFS`
unit type, dropping the IFS unit and retiring afclite move behind a check for
the AD5X. The core reads the printer's id from `/etc/kiln/device.json`; a
missing or unreadable file means AD5X, as Kiln itself treats it.

**The config part** is chosen by Kiln, through `parts` in `plugin.json`. A part
can ask for features and parameters but not for a printer by name, so:

| Part | Condition |
|---|---|
| `printers/ifs.cfg` | requires `filament.ifs` |
| `printers/u1.cfg` | requires `tool.multi` and `filament.lanes`; enough only while the Creator 5 is not supported |
| `printers/flsun.cfg` | no feature identifies it |

Features alone don't settle it: our Kiln branches describe the Creator 5 and
the U1 with the same tool and lane features (both `docked_head`, four lanes),
and nothing tells a T1 or V400 apart. Open question 3 is about this. Each
printer module also checks the id itself and stops with a clear message on the
wrong printer.

**The owner's own settings** stay in
`/home/klipper/printer_data/config/AFC/`, included last, as `afc_unit.cfg` is
now. Updates never touch that folder.

### plugin.json changes

- `requires_os`: `1.7` becomes `1.22`, because Kiln only reads `devices`,
  `hardware` and `parts` from 1.22 on. That is Kiln OS v1.3.0, the current
  stable release. **On an AD5X with an older Kiln OS, Kiln skips the new version
  completely: AFC is off and Klipper shows a warning.** Those owners have to
  update Kiln first or stay on v0.4.x, so the release notes must say so at the
  top.
- `devices`: `flashforge,ad5x` and `snapmaker,u1` first; `flsun,t1` and
  `flsun,speeder-pad` when that part is tested. A printer is listed only once
  it has been tested.
- `provides: ["lanes"]` is not needed: Kiln's `kiln_lanes` already steps back
  when Klipper has an `AFC` object.
- `hosts: ["klippy"]`: AFC can't run on Kiln's Rust host.

Kiln's plugin list also has its own entry for `afc`. It names only the AD5X and
requires `filament.ifs`, so `INSTALL_PLUGIN` will refuse on a U1 until that
entry changes. That is a small pull request to kiln-os. A copy cloned by hand
works before then.

## The U1 part

AFC already supports the U1 itself (`AFC_Toolchanger`, the head and feeder
settings in `templates/AFC_Hardware_U1.cfg`, the load macros in
`templates/u1_macros/`). This plugin brings that to Kiln and adds what our
U1_AFC bridge fixed on PAXX.

### From AFC

- The four `[AFC_extruder e0..e3]` sections and AFC's six U1 macros. Our copy
  sits in `printers/u1.cfg`; a test compares it with the pinned AFC so that an
  upstream change is noticed.
- AFC recognizes a U1 by `Printer.get_snapmaker_config_dir`. Kiln builds
  Snapmaker's own Klipper 2.2.0, which has it, so AFC's U1 code should switch
  on by itself. Check this first.
- The template needs two changes: `VarFile` moves from `/home/lava/...` to
  Kiln's folder, and `auto_home: True`.

### From U1_AFC

| Piece | Plan |
|---|---|
| Loads made on the screen or feeder mark the AFC lane loaded | Kept, and unloads too: the head's switch still sees the tip after the U1's unload |
| Spool, material and color from the head's tag reach the lane | Keep the behavior, new source: lanetag-klipper (below) |
| Head runout pauses, or switches to the runout lane | Kept. AFC still ignores it for every lane it has not loaded since Klipper started, and prints on without filament |
| Empty side feeder pauses when there is no runout lane | Dropped after the test on the real U1: a message only, and the print goes on until the filament ends at the head |
| Orca's or the screen's filament-to-head choice for a print | Kept, rewritten to use AFC's own mapping. AFC's version reads the choice 5 seconds after the start, so the first heads can be wrong, and keeps it for later prints |
| SpoolLink support | Drop; Kiln has no SpoolLink |
| `install.sh` and PAXX paths | Drop; Kiln installs plugins |
| The planning functions and `test_plan.py` | The map function is kept in `afc_kiln_u1.py` with its tests in `test_u1.py`; the spool planning is LaneTag's (`u1_afc.py`) |

U1_AFC stays available for PAXX and gets a note pointing here for Kiln.

### Spools

One owner per piece of data:

- **AFC** owns each lane's spool and writes `lane_data`.
- **lanetag-klipper** reads the tags with the heads' readers and hands each
  spool to AFC with `SET_SPOOL_ID`. With AFC there it keeps no spool itself,
  leaves Moonraker's active spool to AFC and writes no lane records. This is a
  change in lanetag-klipper (`platforms/u1_afc.py`), not released yet: with an
  older version both would keep the heads' spools.
- **print_task_config** (the U1's own record, which the screen and Orca use)
  is written by AFC from the lane. In November AFC wrote the sub-type as
  `NONE`, which blocked Orca's filament matching. It still does, and it also
  erases the U1's type and color for lanes AFC knows nothing about. The plugin
  stops that for lanes without a Spoolman spool. For lanes with one it sets the
  sub-type from the filament's name in Spoolman ("PLA Matte Red" is Matte, the
  names are the U1's), else keeps the tag's, else Basic, and sets the U1's flag
  for soft filament.

What the simulator showed (`tests/emu_kiln_u1_spools.py`, with a real Moonraker
and Spoolman):

- The tags are read before AFC's PREP, and AFC clears a lane that gets a spool
  that early. LaneTag waits for PREP.
- AFC fetches a spool from Spoolman after the command has returned, and refuses
  one that another lane still has. LaneTag first clears the lanes whose spool
  changed, then gives AFC one spool at a time.
- AFC leaves the spool on a lane whose filament was pulled out, so the next
  filament would be booked on it. The plugin clears the lane, unless
  `remember_spool` is on.
- The U1 reads a tag twice, and the second read puts the tag's own values back
  over the spool's. The plugin writes the spool's again after five seconds.
- AFC refuses a spool without a remaining weight. Kiln's LaneTag adds unknown
  tags to Spoolman by itself, and a tag that has no weight on it (OpenSpool)
  gives no weight. With AFC, LaneTag adds such a spool with 1000 g and says
  `1000 g assumed`. For a spool already in Spoolman without a weight, or with
  nothing left, LaneTag gives the reason; the lane then has the tag's material and
  color but no spool until the weight is set and the tag is read again.
- On a new Moonraker database the AFC panels show "Error getting data from
  moonraker" once: AFC looks for its statistics, which don't exist yet.

Not covered: OrcaSlicer itself (only the two records it reads were checked).

AFC's developers have said that RFID on the U1 is their next task (#991). When
it lands we compare it with LaneTag and keep one of them, not both.

### Klipper patch

On PAXX, AFC needed one change in Klipper's `extruder.py`: a raised "Invalid
extruder name" error becomes a logged warning. Snapmaker's published source has
that error, and Kiln's U1 patches don't change it. Klipper is read-only on Kiln.
It was not needed in any simulator test (start-up, head changes, loads, remapped
prints), so there is no patch.

### Found on the simulator

- AFC's U1 code switches on under Kiln by itself.
- AFC's own unload stops with "Filament stuck in toolhead", because the head's
  switch still sees filament after the 60 mm retract. The plugin unloads with
  the U1's feeder instead (`custom_unload_cmd`). Whether a real U1 has the same
  problem is a question for phase 4; the feeder's unload is right either way.
- A runout lane in another head takes over, but AFC then goes on treating the
  empty head as loaded. The plugin marks it empty.
- After a runout pause: new filament in, loaded on the U1, `RESUME` works.
- `T4` to `T31` stay Kiln's own macros. They follow the print's map, but AFC
  doesn't check that the head is loaded.

### Found on the real U1

2026-12-28, Kiln OS image 5e985ef, plugin 422d591, LaneTag 199d96a:

- Start-up and PREP, `T0` to `T3`, and one unload and reload of head 1 with the
  U1's feeder all pass. A head change takes about 5 seconds.
- The head's switch still sees filament after the feeder's unload, as on the
  simulator, so AFC's own unload would have stopped there.
- A HelixScreen that was already running when AFC was installed keeps its own U1
  driver and overwrites AFC's `lane_data`. That includes HelixScreens on other
  computers. After a restart it uses AFC and leaves the records alone. The
  simulator tests ran without HelixScreen and missed this.
- Not AFC: head 3 often needs a second pick-up. It did so before AFC was
  installed, and with the U1's own `PICK_EXTRUDER2`.
- Prints pass: one color, a four-filament file mapped to three heads, and a
  cube on all four heads. No AFC errors or pauses, and Spoolman is charged per
  head.
- Runout with the filament cut before the feeder: the print pauses by itself, a
  reload with `TOOL_LOAD` and `RESUME` work, and the print finishes. The spool
  comes back to the lane from its tag.
- That pause came when the feeder ran empty, with the tube still
  full. The U1 refuses new filament while the head's switch sees any
  (`residual_filament`), its unload backs the strand out only about 40 mm, and
  the end is by then inside the feeder. The strand had to be pulled out at the
  head with the tube off. The print now goes on until the end passes the head's
  switch and pauses there, as `tail_runout` does on the AD5X. The simulator
  missed this because its test took the old strand out by itself; it now also
  checks that the feeder refuses. Repeated on
  the real U1 with 5b094b4: 9 minutes of printing from the tube, a pause at the
  head, and the new filament went in, loaded and printed on with the tube left
  in place.
- Removal passes: after `DISABLE_PLUGIN` and a Klipper restart, Klipper's
  objects, commands and settings are the same as before the install. LaneTag
  finds the spools again from their tags, and HelixScreen, once restarted,
  writes `lane_data` again. What stays: the plugin's own folder,
  `config/AFC/AFC.var.unit`, and two Moonraker database entries (`afc_stats`,
  and HelixScreen's `helix-screen-afc-overrides`).
- AFC keeps showing the runout message after the print has resumed and
  finished, although its error state is cleared.

### Extra lanes on the U1

A BoxTurtle or similar feeding one head is a later step. PAXX's CAN bus rules
would be the starting point, and Kiln's U1 kernel and network setup would need
to support it. It doesn't affect the first version.

## The FLSUN part

`deltakit-afc/extras/flsun_afc.py` moves over with these points:

- **T1 hotend relay.** Kiln's T1 also powers the hotend through a relay on PD6
  (`relay_pin`), switched by its `M104`, `M109` and `SET_HEATER_TEMPERATURE`
  macros. AFC sets the heater directly and bypasses them, so the hotend would
  never heat. The hook from deltakit-afc is needed here too, and the pin has the
  same name.
- **Runout sensor.** On the T1 it is PE7 with Kiln's own confirm macro. AFC
  needs the pin as its toolhead sensor, so Kiln's pause has to be off while AFC
  is on. On the V400 it is PA4, and there is no hotend relay.
- **Setup.** The owner has to pick a unit and enter its board's address.
  deltakit-afc does this with a script and holds AFC back until the address is
  filled in. On Kiln this becomes a command or a setup wizard step.

deltakit-afc stays for printers on DeltaKit.

## Risks

| Risk | What we do |
|---|---|
| Kiln on the U1 is new; no complete print has been confirmed yet | Do the simulator work now, touch the printer only after normal prints are reliable |
| A U1 change breaks the AD5X, which people use daily | Phase 1 moves code without changing behavior, and must pass every existing AD5X test before anything else is added |
| One AFC version for all printers | One pin; an AFC update has to pass the tests of every supported printer |
| Releases reach everyone: Kiln follows the tags | Keep U1 work on a branch until it is tested; no tag from it |
| AFC fixes not in our pin: loading while paused then resuming on a U1 (#1003), purge length (#976) | Our own guard covers part of the first. Move the pin when both reach a stable AFC release, or test AFC's DEV branch on the simulator |
| Two programs writing lanes or the same macros | On the U1 `emu_kiln_u1_spools.py` checks that `lane_data` has only AFC's records, and that a print works with both plugins' `SDCARD_PRINT_FILE`. A list of every replaced macro on each printer is still to do |

## Phases

Each phase ends in something that works, and nothing is pushed or tagged
without a decision.

1. **Split without changing behavior.** Separate the core from the IFS part,
   move the IFS settings to `printers/ifs.cfg`, new `plugin.json`.
   *Done when:* all existing AD5X tests pass unchanged, and Klipper on an AD5X
   ends up with the same AFC settings as v0.4.1.
2. **U1 on the simulator.** Kiln's U1 configuration with the plugin.
   **Done 2026-12-28** (`tests/emu_kiln_u1.py`, ten scenarios).
   *Done when:* Klipper starts, AFC's PREP finishes with four lanes, `T0`-`T3`
   change heads through AFC, and a load, an unload, a load while paused, and a
   runout all behave. This also answers the "test first" rows above.
   The simulated U1 runs Snapmaker's and PAXX's software so far; adding Kiln's
   configuration is part of this phase.
3. **Spools on the U1.** lanetag-klipper to AFC, Spoolman, Orca's filament
   list, the AFC panels in Mainsail, Fluidd and HelixScreen. Includes the
   lanetag-klipper change.
   **Done 2026-12-28** (`tests/emu_kiln_u1_spools.py`, seven scenarios, and the
   three AFC panels looked at with four spools).
   *Done when:* a scanned tag shows the same spool everywhere and only AFC
   writes the lanes.
4. **The real U1.** Only when you say so. In order: start-up and PREP, head
   changes without filament, one load and unload, a single-color print, a
   four-color print, a deliberate runout.
   **Done 2026-12-28** (findings above; the runout needed a change).
   *Done when:* all of these pass, and removing the plugin leaves the U1 as it
   was.
5. **Release.** *Prepared 2026-12-28, not pushed:* v0.4.2 is merged in, the README
   has a U1 section, and all AD5X and U1 tests pass, also a head change that
   fails in a print (`failed_change`). LaneTag's `u1-afc` branch has to be
   released with it (v0.19.0). Kiln's plugin list can name the U1 only when
   Kiln OS knows that printer; until then U1 owners clone the plugin. README per printer, `snapmaker,u1` in `devices`, the Kiln plugin
   list entry, a tag marked experimental for the U1.
6. **T1 and V400.** The FLSUN part on the simulator, then with a real unit.
7. **Creator 5**, once Kiln's own tool handling there has settled.

Phases 1 to 3 need no printer.

## Open questions

1. **Older Kiln OS on the AD5X.** Decided: Kiln OS v1.3.0 is the minimum.
2. **Is AFC on the U1 useful enough without extra lanes?** It gives the AFC
   panels, runout to another head, and the same handling as your other
   printers. It adds no colors. Recommended: yes, as an optional plugin.
3. **How the right part gets loaded.** Either Kiln's `parts` learns to accept
   `devices`, or the core adds the settings itself after reading the printer's
   id. Recommended: ask for the first, a small addition to Kiln that other
   plugins could use. Kiln leaves `devices` out of `parts` on purpose today, so
   it may be turned down; then the core does it. The U1 can start with the
   feature condition above either way.
4. **AFC version for the U1 work.** Recommended: develop on the current stable
   pin and test AFC's DEV branch next to it, because the U1 fixes land there
   first.

## Checked against

- afc-kiln v0.4.1; AFC pin `dd4adc8` (v1.3.0) and AFC main `790e74d`
- U1_AFC `975796c`; deltakit-afc v0.2.4
- kiln-os upstream main `7277b8a8` (plugin API 1.28), and the local U1 and FLSUN
  branches (API 1.29)
- The U1 running Kiln, read-only: features, `compatible` names, Klipper objects

Tried on the simulator only: everything about the U1. Read from code but not
tried: everything about the T1 and V400 on Kiln.
