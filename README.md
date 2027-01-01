# Power-Loss Recovery for the Elegoo Centauri Carbon 1 and 2

A Klipper module for printers running [COSMOS](https://github.com/OpenCentauri/cosmos) firmware. When mains power fails during a print, it saves where the print was. When power returns, it offers to carry on from there.

It works with four setups, and detects which one you have:

| | Without CANVAS | With CANVAS |
| --- | --- | --- |
| **Centauri Carbon 1 (CC1)** | Supported | Supported, simulator-tested only |
| **Centauri Carbon 2 (CC2)** | Supported, partly tested on hardware | Supported, simulator-tested only |

> [!WARNING]
> **This is experimental.** The current version, including all of its CANVAS support, has been checked in a simulator but not yet with a real save and resume on a printer. Test it on a cheap print before you rely on it. See [What has been tested](#what-has-been-tested).

> [!IMPORTANT]
> **Original author: [jagonmo](https://gist.github.com/jagonmo).** This project is a derivative of jagonmo's [`power_loss` module](https://gist.github.com/jagonmo/b14d6420d6d4af3de0ad6a0cdce5524c), and nearly everything here builds on that work. See [Credits](#credits-and-license).

## Contents

- [Quick start](#quick-start)
- [What it does](#what-it-does)
- [What has been tested](#what-has-been-tested)
- [Install](#install)
    - [1. Install COSMOS](#1-install-cosmos)
    - [2. Connect over SSH](#2-connect-over-ssh)
    - [3. Run the installer](#3-run-the-installer)
    - [4. Add the config](#4-add-the-config)
    - [5. Reboot and check](#5-reboot-and-check)
    - [Install without internet](#install-without-internet)
    - [Installer options](#installer-options)
    - [What the installer changes](#what-the-installer-changes)
    - [Manual install](#manual-install)
- [Test it safely](#test-it-safely)
- [Resume a print](#resume-a-print)
- [CANVAS](#canvas)
- [Commands](#commands)
- [Configuration](#configuration)
- [Update, roll back, uninstall](#update-roll-back-uninstall)
- [How it works](#how-it-works)
- [Hardware and pins](#hardware-and-pins)
- [Known limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)
- [Report a problem](#report-a-problem)
- [Resources](#resources)
- [Credits and license](#credits-and-license)

## Quick start

You need a printer that already runs COSMOS, its IP address, and no print running.

1. Connect to the printer with `ssh root@<printer-ip>` and run the installer:

   ```sh
   curl -fsSL https://raw.githubusercontent.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/main/install.sh | sh
   ```

2. Paste the `[power_loss]` section it prints into `printer.cfg` in the web interface, and save the file.
3. Type `reboot` in the SSH session.
4. Wait about 30 seconds after the printer is back, then run `POWER_LOSS_STATUS` in the web interface's console. Look for `charge_done=True` and `save_path_writable=True`.
5. [Test it](#test-it-safely) on a small print.

## What it does

- **Detects an outage** from the mainboard's own power-outage sensor, and ignores flickers shorter than 0.05 seconds.
- **Saves the print** while the mainboard runs on its supercapacitor for a few seconds: position, temperatures, fan, speed, place in the G-code file and, with CANVAS, the loaded lane.
- **Protects your files** by making the writable filesystems read-only before the board loses power.
- **Offers three choices** when the printer is back: **Resume Precise**, **Resume Safe** or **Discard**.
- **Reloads the right filament** on a CANVAS printer before it goes back to the part.
- **Checks itself at startup.** It warns you if the state file can't be written, and refuses to start with the other model's pins.

> [!NOTE]
> This is not a UPS. Printing stops the moment mains power is lost. The supercapacitor only gives the board enough time to save.

## What has been tested

| Setup | On a real printer | In the simulator (current version) |
| --- | --- | --- |
| CC1 | jagonmo cut the power on a real CC1 with the original module, and the board stayed alive for about 5–15 seconds. A CC1 user also reported successful resumes with an earlier version of this module, and later failures with a large file ([issue 1](https://github.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/issues/1)). | Save and resume passed |
| CC2 | With an earlier version on one idle CC2: the sensor pin, its polarity, outage detection and the read-only remount all worked. Not tested: a save during a print, a resume, and the charge pin. | Save and resume passed |
| CC1 with CANVAS | Not tested | Save and resume passed |
| CC2 with CANVAS | With the current version on one idle CC2: it found the CANVAS and the loaded lane, ran 13 hours without a false alarm, detected an unplugged mains cable with `detection=ioctl`, made the filesystems read-only, and started normally afterwards. Not tested: a save during a print, and a resume. | Save and resume passed |

The simulator ran the real COSMOS Klipper code, macros and CANVAS add-on with simulated controllers. It covered outages in the middle of a layer, while paused and during a filament change, and a filament jam during the resume. The CANVAS motors, filament sensors and temperatures were faked, so it can't show how real filament behaves, whether the sensor fires on your printer, or whether the supercapacitor lasts long enough.

If you test it on a real printer, [please say how it went](#report-a-problem), good or bad.

## Install

The installer runs **on the printer, over SSH**, not on your computer. The steps are the same for all four setups.

### 1. Install COSMOS

Follow the official [COSMOS install guide](https://docs.opencentauri.cc/klipper-conversion/cosmos/install/), which covers both the CC1 and the CC2.

- **CC2:** support was added in COSMOS 26.10.0.
- **CANVAS:** support was added in COSMOS 26.08.0. Make sure it is [turned on](#turn-canvas-on).
- **Centauri 2 without "Carbon" (C2):** COSMOS uses the same build as for the CC2, so this module treats it as a CC2. Nobody has tested that.

### 2. Connect over SSH

On your computer, open a terminal (PowerShell on Windows) and run this with your printer's IP address:

```sh
ssh root@<printer-ip>
```

Type `yes` if it asks you to accept the host key. COSMOS is built with an empty root password, so press Enter if it asks for one. If that is refused, try `OpenCentauri`, the password of OpenCentauri's patched firmware.

> [!WARNING]
> Anyone on your network can log in the same way. Set a password by running `passwd` on the printer, and never expose its SSH port to the internet.

### 3. Run the installer

```sh
curl -fsSL https://raw.githubusercontent.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/main/install.sh | sh
```

It shows the model it found and asks you to confirm. It also says whether CANVAS is turned on. To skip the question, name the model:

```sh
curl -fsSL https://raw.githubusercontent.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/main/install.sh | sh -s -- --model cc1
```

Use `cc2` for a CC2. The installer stops if you name the wrong printer. If you'd rather read the script before running it, download `install.sh`, open it, and run it with `sh install.sh`.

### 4. Add the config

Paste the section that the installer printed into `printer.cfg` in the web interface, and save it. For a CC1 it is:

```ini
[power_loss]
printer_model: cc1
save_path: /data/power_loss_state.json
# Must match the Z lift in your [homing_override]:
homing_override_z_lift: 5.0
```

On a CC2 the model line is `printer_model: cc2`. CANVAS needs nothing extra. Every other option is under [Configuration](#configuration).

Don't put the section in a `klipper-readonly` file, because COSMOS resets those with every update.

### 5. Reboot and check

With no print running, type `reboot` in the SSH session, or run `REBOOT_MACHINE` in the console. About 30 seconds after the printer is back, run this in the console:

```
POWER_LOSS_STATUS
```

A healthy CC2 with CANVAS answers like this:

```
model=cc2 sensor=GPIO201 charge=GPIO116 rail_guard=203 charge_done=True saved=False pending_resume=False detection=polling save_path_writable=True canvas=yes(lane=CANVAS_2)
```

| Field | What you want to see |
| --- | --- |
| `model` | Your printer: `cc1` or `cc2`. |
| `sensor`, `charge`, `rail_guard` | `GPIO192`, `GPIO65`, `203` on a CC1. `GPIO201`, `GPIO116`, `203` on a CC2. |
| `charge_done` | `True` after about 30 seconds. This is a timer, not a measurement. |
| `saved` | `False`. `True` means an outage was detected since Klipper started. |
| `pending_resume` | `False`, unless a saved print is waiting for you. |
| `detection` | `ioctl` or `polling`. Both work. See [Detecting the outage](#detecting-the-outage). |
| `save_path_writable` | `True`. If not, an outage would **not** be saved. |
| `canvas` | `yes(lane=...)` with CANVAS (`lane=None` means nothing is loaded), `starting` just after boot, or `no`. |

Then [test it](#test-it-safely) before you rely on it.

### Install without internet

If the printer has no internet access, download `install.sh` and `power_loss.py` to a folder on your computer. In that folder, run:

```sh
scp install.sh power_loss.py root@<printer-ip>:/tmp/
ssh root@<printer-ip>
sh /tmp/install.sh
```

The installer uses the `power_loss.py` next to it instead of downloading one. If `scp` fails with an SFTP error, use `scp -O`.

### Installer options

Add options after `sh -s --`, for example `... | sh -s -- --model cc2 --yes`.

| Option | What it does |
| --- | --- |
| `--model cc1`, `cc2` or `custom` | Skips detection and the question. |
| `--sensor N`, `--charge N`, `--rail N` | Linux GPIO numbers for `--model custom`. The rail pin is only guarded, never driven. |
| `--printer-cfg PATH` | Appends the `[power_loss]` section to this file, after a backup. Skipped if the file already has the section. |
| `--yes`, `-y` | Accepts the detected model without asking. Fails if none is detected. |
| `--no-persist` | Doesn't change the startup script, so the module is gone after a reboot. |
| `--uninstall` | Removes the module. See [Uninstall](#uninstall). |
| `--no-mount` | Copies files only, without mounting or checking for root. For testing the installer. |
| `--help`, `-h` | Shows the options. |

These environment variables change what is downloaded. Set them on the `sh` side of the pipe, as in `curl ... | POWER_LOSS_REF=<commit> sh`.

| Variable | What it does |
| --- | --- |
| `POWER_LOSS_REF` | Branch, tag or commit to download. Default: `main`. |
| `POWER_LOSS_REPO` | Repository to download from, as `owner/name`. |
| `POWER_LOSS_SHA256` | Refuses `power_loss.py` unless it has this checksum. |
| `POWER_LOSS_UPPER`, `POWER_LOSS_WORK` | Where the overlay files are kept. Defaults: `/data/klipper-extras-upper` and `/data/klipper-extras-work`. |

### What the installer changes

COSMOS keeps Klipper's `extras` folder on a read-only filesystem, so the module goes into an overlay on top of it.

| Path on the printer | What it is |
| --- | --- |
| `/data/klipper-extras-upper/power_loss.py` | The module. It appears as `/usr/share/klipper/klippy/extras/power_loss.py`. |
| `/data/klipper-extras-work` | Work folder that the overlay needs. |
| `/etc/init.d/klipper` | Gets a marked block that mounts the overlay at every boot. |
| `/etc/init.d/klipper.bak-power_loss` | Backup of that script. |
| `/data/power_loss_state.json` | The saved print. The module writes this, and only after an outage. |

It checks that `/data` is writable and that the module is valid Python before it installs anything. It never restarts Klipper or the printer. If it can't change the startup script, it prints the block for you to add yourself. Running it again is safe.

### Manual install

<details><summary>Commands to install without the script</summary>

Copy `power_loss.py` to the printer, then run:

```sh
mkdir -p /data/klipper-extras-upper /data/klipper-extras-work
cp power_loss.py /data/klipper-extras-upper/power_loss.py

mount -t overlay klipper-extras-overlay \
    -o lowerdir=/usr/share/klipper/klippy/extras,upperdir=/data/klipper-extras-upper,workdir=/data/klipper-extras-work \
    /usr/share/klipper/klippy/extras
```

To keep it after a reboot, add this inside the `start)` block of `/etc/init.d/klipper`, before the `start-stop-daemon` line:

```sh
if ! grep -q '^klipper-extras-overlay ' /proc/mounts; then
    mount -t overlay klipper-extras-overlay \
        -o lowerdir=/usr/share/klipper/klippy/extras,upperdir=/data/klipper-extras-upper,workdir=/data/klipper-extras-work \
        /usr/share/klipper/klippy/extras
fi
```

Then [add the config](#4-add-the-config) and reboot.

</details>

## Test it safely

Do these in order, and stop if one fails.

1. **Read the sensor.** With mains on, run `POWER_LOSS_TEST_READ N=100`. You should see only zeros. If they are all ones, set `invert_sensor: True`. With `detection=ioctl` the sensor is read four times a second, so wait 25 seconds after startup to see all 100.
2. **Test while idle.** With no print running, unplug mains for about 10 seconds and plug it back in. Look for `power_loss: OUTAGE DETECTED` in `klippy.log`. Nothing is saved, because nothing was printing.
3. **Test a print.** Start a small, cheap print and let it finish a few layers. Unplug mains, wait 10 seconds, and plug it back in.
4. **Resume with Resume Safe** and stay at the printer, ready to stop it. The nozzle should heat, move up, home X and Y, purge at the tray, and only then return to the part.
5. **With CANVAS,** repeat steps 3 and 4 with a two-colour print. An outage during a filament change is the hardest case.

If the printer never lost power completely, reboot it after each test, because its filesystems are now read-only.

## Resume a print

### Before you choose

- **The part is still stuck to the bed.** If it has lifted or moved, choose **Discard**.
- **The nozzle and part are clear** of blobs and strings, and so is the purge tray.
- **Filament is loaded,** including every CANVAS lane the print still needs.
- **The G-code file is still there.** If you print from a USB stick, leave it plugged in.
- **The printer has rebooted** since the outage. If it never turned off, reboot it first.

> [!WARNING]
> **Don't home Z (`G28` or `G28 Z`) while the part is on the bed.** The nozzle would hit the part. The resume only homes X and Y.

### Which one to choose

The prompt appears in the web interface shortly after boot. You can also run the commands yourself.

| | Resume Safe (recommended) | Resume Precise |
| --- | --- | --- |
| Command | `POWER_LOSS_RESUME_SAFE` | `POWER_LOSS_RESUME` |
| Continues from | The last layer change | The moment of the outage |
| Prints again | Up to one layer | Very little |
| Main risk | A thicker spot where plastic is printed twice | A gap, a blob or a collision, because the saved position can be slightly off |

If the outage came before the first layer change was recorded, Resume Safe uses the precise position instead. To throw the saved print away, choose **Discard** or run `POWER_LOSS_DISCARD`.

Neither choice gives a perfect print. Expect a visible line where it continued.

### If the resume stops with an error

The saved print is kept until the print is running again, so you can fix the problem and resume once more. The heaters may still be on. If you give up, run `POWER_LOSS_DISCARD` and turn them off.

## CANVAS

CANVAS works the same way on both models. COSMOS drives it with the AFC add-on, and this module finds that when Klipper starts. There is nothing to set in `[power_loss]`, and nothing to reinstall if you add a CANVAS later.

### Turn CANVAS on

CANVAS needs this in the `[extras]` section of `cosmos.conf`, which you can edit in the web interface:

```ini
elegoo_canvas = True
```

Recent COSMOS versions can detect a CANVAS and set this for you, so check it before you change it. Reboot the printer after a change. `POWER_LOSS_STATUS` should then show `canvas=yes(...)`.

> [!WARNING]
> On a CC1 with the CANVAS toolhead board, COSMOS makes an emergency stop with a **fire hazard** message if this setting is off, because the nozzle temperature would be read wrongly. Don't work around that message. Turn the setting on.

### What the module does differently

- **It saves the loaded lane.** If the resume point needs another lane, it cuts and unloads the current filament, then loads and purges the right one. This happens before the nozzle goes back down to the part. It is common with Resume Safe, which goes back to an earlier point.
- **It handles an outage during a filament change.** It saves the position on the part, not the position at the cutter or tray, and repeats that change when you resume.
- **It changes filament at the print's own temperature,** not at the default for that material.
- **It purges with COSMOS's `PURGE` macro,** because a CC1 with a CANVAS toolhead wipes differently from a stock CC1.
- **It respects the bypass.** A print made through the bypass resumes without touching CANVAS.

### When filament is stuck halfway

An outage during a filament change can leave CANVAS's records and the real filament out of step. The resume checks this before it heats or moves anything, and tells you what is wrong:

| Message | What to do |
| --- | --- |
| CANVAS lists a lane as loaded, but there is no filament at the toolhead sensor | Check that the filament is back in the CANVAS, then run `UNSET_LANE_LOADED`. |
| There is filament in the toolhead, but CANVAS doesn't know from which lane | If the extruder grips the filament, run `SET_LANE_LOADED LANE=CANVAS_2` with your lane. Otherwise pull it back out of the toolhead. |
| The print needs a lane which is empty | Load filament into that lane. |
| The bypass is on | Turn the bypass off. |
| CANVAS is still starting | Wait a few seconds. |
| CANVAS support is not loaded | Set `elegoo_canvas = True` in `cosmos.conf` and reboot. |
| CANVAS could not load the lane | The heaters are still on. Clear the jam without homing Z. |

Then resume again. The lanes `CANVAS_1` to `CANVAS_4` are the tools `T0` to `T3`.

## Commands

Run these in the web interface's console.

| Command | What it does |
| --- | --- |
| `POWER_LOSS_STATUS` | Shows the [status line](#5-reboot-and-check). |
| `POWER_LOSS_STATUS RECHECK=1` | Also tests again whether the state file can be written. |
| `POWER_LOSS_RESUME_SAFE` | Resumes from the last layer change. |
| `POWER_LOSS_RESUME` | Resumes from the moment of the outage. |
| `POWER_LOSS_DISCARD` | Deletes the saved print. |
| `POWER_LOSS_TEST_READ N=100` | Shows the last sensor readings: 50 by default, 200 at most. Safe during a print. |

## Configuration

All options go in the `[power_loss]` section of `printer.cfg`. Each one has a default, so only add what you want to change. Reboot the printer or run `RESTART` afterwards, with no print running.

### Printer and pins

| Option | Default | Description |
| --- | --- | --- |
| `printer_model` | detected | `cc1`, `cc2` or `custom`. Startup fails if it names the wrong printer. |
| `sensor_gpio` | CC1 `192`, CC2 `201` | Linux GPIO of the outage sensor. Required for `custom`. |
| `charge_gpio` | CC1 `65`, CC2 `116` | Linux GPIO that turns on supercapacitor charging. Required for `custom`. |
| `rail_gpio` | `203` | A pin that must never be driven. Startup fails if it is also the sensor or charge pin. No default for `custom`. |
| `invert_sensor` | `False` | Set to `True` if the sensor reads `1` with mains on. |

### Detecting and saving

| Option | Default | Description |
| --- | --- | --- |
| `debounce_time` | `0.05` | Seconds an outage must last before it counts. |
| `poll_interval` | `0.01` | Seconds between sensor readings when polling. |
| `charge_time` | `30` | Seconds until `charge_done` shows `True`. |
| `save_path` | `/data/power_loss_state.json` | Where the print is saved. Must be on a writable partition. |

### Resuming

| Option | Default | Description |
| --- | --- | --- |
| `z_hop` | `10.0` | Millimetres to lift before homing X and Y. Limited automatically near the top of the printer. |
| `travel_speed` | `3000` | Speed of the resume moves, in mm/min. |
| `homing_override_z_lift` | `5.0` | Must match the Z lift in your `[homing_override]`. COSMOS uses 5 mm on both models. **If this is wrong, the resumed Z height is wrong.** |
| `move_temp` | `200.0` | Nozzle temperature to reach before the first move, so that a stuck nozzle comes free. |
| `purge_mm` | `15.0` | Millimetres of filament to purge before resuming. `0` skips the purge. A CANVAS filament change uses its own purge instead. |
| `tray_macro` | see below | Your own macro to move to the purge tray. Leave it blank to skip the purge and wipe. |
| `wipe` | CC1 `True`, others `False` | The built-in wipe at the CC1 tray. Not allowed on other models, and not used with CANVAS. |

If you don't set `tray_macro`, the purge depends on the setup:

| Setup | Purge |
| --- | --- |
| CC1 without CANVAS | `MOVE_TO_TRAY`, then `purge_mm` of filament, then the built-in wipe |
| CC2, or any model with CANVAS | COSMOS's `PURGE` macro |
| `custom` without CANVAS | None |

If you set your own `tray_macro` on a CC1, the built-in wipe still runs after it. Set `wipe: False` if you don't want that.

### Custom boards

`printer_model: custom` is for any other board. You must find the pins yourself:

```ini
[power_loss]
printer_model: custom
sensor_gpio: <number>
charge_gpio: <number>
rail_gpio: <number>
```

> [!CAUTION]
> A wrong pin number on a power rail can damage the board. Set `rail_gpio` too, so that the module can guard it.

## Update, roll back, uninstall

### Update

1. Make sure no print is running and no saved print is waiting. `POWER_LOSS_STATUS` should show `pending_resume=False`.
2. Run the installer again over SSH, then reboot:

   ```sh
   curl -fsSL https://raw.githubusercontent.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/main/install.sh | sh
   reboot
   ```

3. Run `POWER_LOSS_STATUS` to check it.

The reboot matters. `RESTART` and `FIRMWARE_RESTART` keep the old module in memory. The installer prints the config section again, which you can ignore if you already have it.

To check which version is installed, compare the two checksums:

```sh
sha256sum /usr/share/klipper/klippy/extras/power_loss.py
curl -fsSL https://raw.githubusercontent.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/main/power_loss.py | sha256sum
```

### After a COSMOS update

A COSMOS update can overwrite `/etc/init.d/klipper`, and the module is then missing at the next boot. Check with:

```sh
grep -c power_loss-overlay-begin /etc/init.d/klipper   # should print 1
grep klipper-extras-overlay /proc/mounts               # should print one line
```

If either check fails, run the installer again and reboot.

### Roll back

Put an older commit from the [commit history](https://github.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/commits/main) in both places, then reboot:

```sh
curl -fsSL https://raw.githubusercontent.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/<commit>/install.sh | POWER_LOSS_REF=<commit> sh
reboot
```

Versions from before CANVAS support don't work with a CANVAS.

### Uninstall

1. Remove the `[power_loss]` section from `printer.cfg`. Klipper won't start if the section is there without the module.
2. Run this over SSH, with no print running:

   ```sh
   curl -fsSL https://raw.githubusercontent.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/main/install.sh | sh -s -- --uninstall
   reboot
   ```

A saved print in `/data/power_loss_state.json` is left alone. Delete it if you don't need it.

## How it works

```mermaid
flowchart TD
    A[Klipper starts] --> B[Charge the supercapacitor]
    B --> C[Watch the outage sensor]
    C -->|Outage lasts 0.05 s| D{Printing or paused?}
    D -->|Yes| E[Save the print]
    D -->|No| F[Save nothing]
    E --> G[Heaters off]
    F --> G
    G --> H[Make the filesystems read-only]
    H --> I[Power returns and the printer boots]
    I --> J{Saved print found?}
    J -->|Yes| K[Ask: Resume Precise, Resume Safe or Discard]
    J -->|No| L[Normal startup]
```

### Detecting the outage

The module tries two methods and shows the active one as `detection=` in the status:

1. **`ioctl`:** the Linux kernel reports each change of the sensor pin, so an outage is noticed at once. As a backup, the module also reads the pin four times a second.
2. **`polling`:** the module reads the pin every `poll_interval` seconds. It uses this if the first method isn't available, for example because another program holds the pin. The reason is in `klippy.log`.

`ioctl` uses version 2 of the kernel's GPIO interface. Older versions of this module used version 1, which newer kernels turn off by default, so they fell back to `polling` on newer COSMOS versions with `Invalid argument` in the log ([issue 1](https://github.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/issues/1)).

If the pin can't be read again after `debounce_time`, the module saves anyway.

### What it saves

The module writes one small file, by default `/data/power_loss_state.json`. It writes a temporary file first and then renames it, so a half-written file is never used.

| Field | Contents |
| --- | --- |
| `timestamp`, `print_duration` | When the outage was handled, and how long the print had run. |
| `canvas` | Whether CANVAS was in use. |
| `extruder_target`, `heater_bed_target`, `fan_speed` | Temperatures and fan speed at the outage. |
| `instant` | The position at the outage, for Resume Precise. |
| `checkpoint` | The position at the last layer change, for Resume Safe, with its layer number. |

`instant` and `checkpoint` each hold a full set: X, Y, Z and E, speed factor, extrusion mode, G-code file and place in it, nozzle target and fan speed. With CANVAS they also hold the lane and whether a filament change was running. The two sets are never mixed.

While a print is paused or changing filament, the toolhead is away from the part. The module then saves the position on the part, and the nozzle target and fan speed from before the pause.

### What happens when you resume

1. **Checks.** It checks the saved data, the G-code file and CANVAS before it heats or moves anything.
2. **Heats** the nozzle to `move_temp` or the print's temperature, whichever is lower, while the bed heats up.
3. **Lifts** by `z_hop`, starting from the saved Z, and homes X and Y. It never homes Z.
4. **Waits** for the full bed and nozzle temperatures.
5. **Prepares the filament.** It changes to the right CANVAS lane if needed, or otherwise purges and wipes.
6. **Returns** to the saved X and Y while still lifted, then lowers to the saved Z.
7. **Restores** the extrusion mode and E position, fan and speed. The extrusion mode and E position come from the G-code file itself. The file is searched in small pieces, so that a large file doesn't stall Klipper.
8. **Continues** the file from the saved place, and deletes the saved print.

## Hardware and pins

| Function | CC1 | CC2 | How the module uses it |
| --- | --- | --- | --- |
| Outage sensor | PG0, GPIO 192 | PG9, GPIO 201 | Reads it |
| Supercapacitor charging | PC1, GPIO 65 | PD20, GPIO 116 | Turns it on |
| Supercapacitor to power rail | PG11, GPIO 203 | PG11, GPIO 203 | **Never touches it** |

The GPIO number is `32 × port letter (A=0) + pin`, so PG0 is 32 × 6 + 0 = 192.

> [!CAUTION]
> **Never use one model's pins on the other.** GPIO 201 is the outage sensor on a CC2, but on a CC1 it controls power to the bed controller. The installer and the module both read the model from the printer and refuse a mismatch.

- **CC1 pins** come from Elegoo's firmware sources (`gpio.h` and `por.cpp`), as worked out by jagonmo and confirmed on a real CC1.
- **CC2 pins** come from the `[por]` section of `printer_dsp.cfg` in Elegoo's `CentauriCarbon2` repository. The sensor is confirmed on one CC2. The charge pin is not.
- The same table is in [COSMOS issue 348](https://github.com/OpenCentauri/cosmos/issues/348).

## Known limitations

- **The current version has no reported resume on a real printer yet.** See [What has been tested](#what-has-been-tested).
- **The first resumed layer can be slightly too high or low.** The saved Z doesn't include a Z offset or bed mesh correction, and the module doesn't restore a Z offset you set during the print.
- **An outage during `PRINT_START` can't be resumed.** Nothing had been printed yet, so discard it and start again.
- **`homing_override_z_lift` must match your macro.** The module can't check this.
- **Resume Safe needs layer information.** Your slicer must send `SET_PRINT_STATS_INFO CURRENT_LAYER=...` at each layer change. Without it, Resume Safe uses the precise position.
- **Any outage longer than `debounce_time` counts,** even if power returns a moment later. The heaters are then off and the filesystems read-only, so reboot the printer.
- **Nothing moves during an outage.** The nozzle isn't lifted off the part, because it isn't known whether the motors still have power.
- **The part can come loose** as the bed cools. The module can't detect that.
- **Polling uses some processor time.** If you see stability problems, try `poll_interval: 0.02`.

## Troubleshooting

Look for lines starting with `power_loss:` in `klippy.log`, which you can download in the web interface.

### Startup and status

| Problem | What to do |
| --- | --- |
| `Unknown command: POWER_LOSS_STATUS` | Check that `[power_loss]` is in `printer.cfg`, then reboot. If it still fails, run the installer again. |
| Klipper reports that `power_loss` isn't a valid config section | The module isn't installed or the overlay isn't mounted. Run the installer again and reboot. |
| `printer_model is 'cc2' but this printer is a 'cc1'`, or the reverse | Remove the `printer_model` line or correct it. |
| `no verified default GPIOs` | `printer_model: custom` needs `sensor_gpio` and `charge_gpio`. |
| Klipper won't start after an update or roll back | Put `#` in front of every line of the `[power_loss]` section and restart Klipper. The error in `klippy.log` usually names the option that is wrong. |
| `save_path_writable=False` | Run `mount \| grep data` and `df -h` over SSH. Fix the path or free some space, then run `POWER_LOSS_STATUS RECHECK=1`. After an outage, reboot first. |
| `canvas=no`, but you have a CANVAS | [Turn CANVAS on](#turn-canvas-on) and reboot. |
| The module is gone after a COSMOS update | Run the installer again and reboot. |

### Outages

| Problem | What to do |
| --- | --- |
| `detection=polling` | Outages are still detected. If the log says `ioctl edge setup failed ([Errno 22] Invalid argument)`, [update the module](#update). |
| An outage isn't detected | Run `POWER_LOSS_TEST_READ N=100`. If it shows ones with mains on, set `invert_sensor: True`. |
| Detected, but nothing was saved | Nothing is saved unless a print is running or paused. Otherwise look for `failed to write state` in the log. |
| The printer can't save files after an outage | Its filesystems are read-only. Reboot it. |

### Resuming

| Problem | What to do |
| --- | --- |
| No prompt after boot | Run `POWER_LOSS_STATUS`. If it shows `pending_resume=True`, run `POWER_LOSS_RESUME_SAFE` yourself. |
| `gcode file not found` | Put the file back in the same place, or plug the USB stick in again. |
| `the outage hit while the print was still starting` | Run `POWER_LOSS_DISCARD` and start the print again. |
| `a print is running` | Finish or cancel that print first. |
| `Timer too close` during a resume | [Update the module](#update). Older versions stalled Klipper while reading a large file. |
| Wrong Z height | Compare `homing_override_z_lift` with the lift in `[homing_override]`. |
| Resume Safe acts like Resume Precise | Your slicer doesn't send layer changes. See [Known limitations](#known-limitations). |
| A CANVAS message | See [When filament is stuck halfway](#when-filament-is-stuck-halfway). |

## Report a problem

[Open an issue](https://github.com/peepsnet/CentauriCarbon-1-2-PowerLoss-Script/issues) and include:

- Your printer model, whether it has a CANVAS, and the COSMOS version.
- The output of `POWER_LOSS_STATUS`.
- The `power_loss:` lines from `klippy.log`, with some lines before and after.
- What the printer was doing (printing, paused, changing filament or idle), what you expected, and what happened.
- The saved state file, if there is one. It contains your G-code file name, so remove that if it's private.

Reports of what worked are just as useful, above all a full save and resume on a CC2 or with a CANVAS.

## Resources

| Topic | Link |
| --- | --- |
| COSMOS source and release notes | [OpenCentauri/cosmos](https://github.com/OpenCentauri/cosmos), [releases](https://github.com/OpenCentauri/cosmos/releases) |
| Install or update COSMOS | [Install guide](https://docs.opencentauri.cc/klipper-conversion/cosmos/install/) |
| `printer.cfg` and `cosmos.conf` | [COSMOS features](https://docs.opencentauri.cc/klipper-conversion/cosmos/features/) |
| Repair a broken config | [Configuration and recovery](https://docs.opencentauri.cc/klipper-conversion/cosmos/troubleshooting/recovery/) |
| Memory and stability | [Stability and memory](https://docs.opencentauri.cc/klipper-conversion/cosmos/troubleshooting/stability/) |
| Community help | [OpenCentauri Discord](https://discord.gg/t6Cft3wNJ3) |

## Credits and license

### Original author: jagonmo

**This project is a derivative of [`power_loss` by jagonmo](https://gist.github.com/jagonmo/b14d6420d6d4af3de0ad6a0cdce5524c).** jagonmo did the hard part, and this README, the module and the installer all follow that design. In particular, these come from the original:

- **The idea and the research.** Working out from Elegoo's official firmware that the Centauri Carbon can detect an outage and keep the board alive on a supercapacitor, and finding the GPIOs involved. That includes the decision never to touch the supercap-to-rail line (GPIO 203).
- **The hardware test.** The real power-cut test on a CC1 running COSMOS, which found 5–15 seconds of hold-up.
- **The module design.** The two saved position packages (`instant` at the outage and `checkpoint` at the last layer change), and the `POWER_LOSS_RESUME` and `POWER_LOSS_RESUME_SAFE` commands.
- **The resume sequence.** Reheating the nozzle before moving, real X/Y homing instead of trusting a saved position, the Z correction for `[homing_override]`, and the tray purge and wipe.
- **Filesystem protection.** Syncing and remounting read-only instead of shutting down, because a full shutdown can leave the board needing a physical replug.
- **Hard-won findings.** Requesting GPIO edge events before exporting the pin through sysfs, because the kernel gives a line only one owner. Resending the resume prompt a few times after boot because the UI may not be connected yet.
- **The names.** The module name, the command names and the config option names.

**What this version adds:** CANVAS support, `printer_model` profiles for CC1, CC2 and custom boards, with the CC2 pins taken from Elegoo's config. It also adds a configurable rail-pin guard, outage debounce, an atomic state save, saving only while a print is running, a configurable tray macro, a pin re-read after the debounce, a startup check of the state file location, and the GitHub installer with update and uninstall support.

Thank you, jagonmo.

### Other sources

The original credits these, and so does this project:

- **Elegoo's official firmware** (`por.cpp`, `virtual_sdcard.cpp`, `break_save.cpp`, `gpio.h`), GPL-3.0, for the detection mechanism, saved-state fields and CC1 GPIO pin numbers. The CC2 `printer_dsp.cfg` `[por]` section supplied the CC2 pins.
- **[KlipperPLR](https://github.com/bigtreetech/KlipperPLR)** (BigTreeTech, forked from Yumi-Lab/Yumi_PLR) for deriving extrude mode and the last `E` value by replaying the G-code file.
- **[docs.opencentauri.cc](https://docs.opencentauri.cc)** for hardware and architecture documentation.
- **[OpenCentauri/cosmos issue 348](https://github.com/OpenCentauri/cosmos/issues/348)**, where the CC1 and CC2 pin table was posted.

### License

The original states that, because its design is based on Elegoo's GPL-3.0 files, any distribution should carry the same license. This version follows that and is distributed under the **GPL-3.0**. Please keep the attribution notices in the source files if you redistribute it.
