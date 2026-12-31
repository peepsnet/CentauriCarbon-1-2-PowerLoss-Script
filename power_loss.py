# power_loss.py -- Power Loss Recovery for Elegoo Centauri Carbon (COSMOS)
#
# ORIGINAL AUTHOR: jagonmo
#   https://gist.github.com/jagonmo/b14d6420d6d4af3de0ad6a0cdce5524c
# This module is a derivative of jagonmo's "power_loss" Klipper module.
# The idea, the reverse engineering of Elegoo's firmware, the pin research,
# the module design (instant + layer-checkpoint state, POWER_LOSS_RESUME /
# POWER_LOSS_RESUME_SAFE), the resume sequence (nozzle reheat, real X/Y
# homing, Z correction for [homing_override], tray purge/wipe), the real
# power-cut testing on a Centauri Carbon 1, and the command and option
# names are all jagonmo's work. Thank you.
#
# Changes in this version: printer_model profiles (CC1 / CC2 / custom),
# configurable rail-pin guard, outage debounce, atomic state save, save only
# while printing, configurable tray macro, and an installer.
#
# Upstream credits carried over from the original: Elegoo's official firmware
# and CC2 config (GPL-3.0), KlipperPLR by BigTreeTech (forked from
# Yumi-Lab/Yumi_PLR) for the G-code replay technique, and
# docs.opencentauri.cc.
#
# License: GPL-3.0, as recommended by the original, because the design derives
# from Elegoo's GPL-3.0 sources. Keep these notices if you redistribute.
#
# Klipper "extras" module. Detects a real mains outage through the
# mainboard's outage-detect GPIO, saves print state to disk using the
# supercapacitor hold-up time, protects the filesystems, and offers a
# guided resume on the next boot.
#
# Supported models (printer_model):
#   cc1    Centauri Carbon 1 -- known pins, used as defaults:
#            PG0  -> Linux GPIO 192  outage detect (input)
#            PC1  -> Linux GPIO 65   supercap charge enable (output)
#            PG11 -> Linux GPIO 203  supercap output to rail -- NEVER USED
#   cc2    Centauri Carbon 2 -- pins from Elegoo's printer_dsp.cfg,
#          converted to Linux numbers. The outage sensor has been confirmed
#          by a real unplug test on one CC2; the charge pin has not been
#          independently verified:
#            PG9  -> Linux GPIO 201  outage detect (input)
#            PD20 -> Linux GPIO 116  supercap charge enable (output)
#            PG11 -> Linux GPIO 203  supercap output to rail -- NEVER USED
#   custom Any other board: sensor_gpio and charge_gpio must be set
#          explicitly, and rail_gpio should be set so it is guarded.
#
# CANVAS (or any other unit driven by the AFC add-on in COSMOS) is detected
# automatically on every model. The active lane is saved with the print state
# and reloaded before the print resumes. See the README's CANVAS section.
#
# printer.cfg (CC1; the pins shown are the CC1 defaults):
#   [power_loss]
#   printer_model: cc1         # default: detected from the device tree
#   sensor_gpio: 192
#   charge_gpio: 65
#   #rail_gpio: 203             # line that must never be touched
#   poll_interval: 0.01
#   debounce_time: 0.05        # outage must persist this long to count
#   charge_time: 30
#   save_path: /data/power_loss_state.json
#   z_hop: 10.0
#   travel_speed: 3000
#   homing_override_z_lift: 5.0   # must match "G0 Z<N>" in [homing_override]
#   purge_mm: 15.0
#   move_temp: 200.0
#   wipe: True                 # run the tray wipe pattern (CC1 coordinates)
#   tray_macro: MOVE_TO_TRAY   # macro that parks at the purge tray; blank
#                              # skips it. Leave it unset on a CC2 or with
#                              # CANVAS to use the firmware's PURGE macro.
#   #invert_sensor: False
#
# Commands:
#   POWER_LOSS_STATUS [RECHECK=1] | POWER_LOSS_RESUME | POWER_LOSS_RESUME_SAFE
#   POWER_LOSS_DISCARD | POWER_LOSS_TEST_READ N=<n>
#
# Detection tiers: raw GPIO v2 ioctl edge events, backed by a slow level check
# -> sysfs polling fallback.

import os
import re
import json
import time
import fcntl
import struct
import logging
import subprocess

GPIO_SYSFS = "/sys/class/gpio"
GPIO_CHIP_PATH = "/dev/gpiochip0"
BOARD_MODEL_PATH = "/proc/device-tree/model"
SCAN_CHUNK = 128 * 1024                # bytes of gcode searched per reactor turn

LEVEL_CHECK_INTERVAL = 0.25            # backup level reads in the edge tier

# ---- GPIO character device v2 uAPI (linux/gpio.h), stdlib only ----
# Kernels no longer enable the older v1 uAPI by default (its ioctls then fail
# with EINVAL). v2 has been there since Linux 5.10.
_LINE_FLAG_INPUT = 1 << 2
_LINE_FLAG_EDGE_RISING = 1 << 4
_LINE_FLAG_EDGE_FALLING = 1 << 5
_EV_ID_RISING = 1

# struct gpio_v2_line_request: offsets[64], consumer, config.flags,
# config.num_attrs, config padding + attrs (unused), num_lines,
# event_buffer_size, padding, fd
_LINEREQ_FMT = "<64I32sQI260xII20xi"
_LINEREQ_SIZE = struct.calcsize(_LINEREQ_FMT)       # 592
# struct gpio_v2_line_values: bits, mask
_LINEVALS_FMT = "<QQ"
# struct gpio_v2_line_event: timestamp_ns, id, offset, seqno, line_seqno, padding
_LINEEVENT_FMT = "<QIIII24x"
_LINEEVENT_SIZE = struct.calcsize(_LINEEVENT_FMT)   # 48


def _iowr(ioc_type, nr, size):
    return (3 << 30) | (size << 16) | (ioc_type << 8) | nr


_GET_LINE_IOCTL = _iowr(0xB4, 0x07, _LINEREQ_SIZE)
_LINE_GET_VALUES_IOCTL = _iowr(0xB4, 0x0E, struct.calcsize(_LINEVALS_FMT))


# Per-model defaults. None means "unknown: the user must set it".
MODEL_PROFILES = {
    "cc1": {
        "sensor_gpio": 192,
        "charge_gpio": 65,
        "rail_gpio": 203,
        "tray_macro": "MOVE_TO_TRAY",
        "wipe": True,
    },
    # CC2: taken from Elegoo's printer_dsp.cfg [por] section
    # (sensor_pin=host:PG9, charge_pin=host:PD20, ctrl_pin=host:PG11) and
    # converted with the Allwinner rule 32*(port letter index)+pin, which
    # reproduces the CC1 numbers. Outage sensor confirmed by an unplug test
    # on one CC2; charge pin not independently verified.
    "cc2": {
        "sensor_gpio": 201,    # PG9
        "charge_gpio": 116,    # PD20
        "rail_gpio": 203,      # PG11
        "tray_macro": "",
        "wipe": False,
    },
    "custom": {
        "sensor_gpio": None,
        "charge_gpio": None,
        "rail_gpio": None,
        "tray_macro": "",
        "wipe": False,
    },
}


def detect_board():
    """cc1 / cc2 from the device tree, or None if it isn't recognized."""
    try:
        with open(BOARD_MODEL_PATH, "rb") as f:
            name = f.read().decode("utf-8", "ignore").lower()
    except OSError:
        return None
    if "centauri carbon 2" in name:
        return "cc2"
    if "centauri carbon" in name:
        return "cc1"
    return None


class SysfsGpio:
    """Minimal sysfs GPIO. Klipper's pin system only covers MCU pins;
    these live on the host SoC."""

    def __init__(self, line):
        self.line = line
        self.path = "%s/gpio%d" % (GPIO_SYSFS, line)
        if not os.path.exists(self.path):
            try:
                with open("%s/export" % GPIO_SYSFS, "w") as f:
                    f.write(str(line))
            except OSError as e:
                if e.errno != 16:  # EBUSY: already exported
                    raise

    def set_direction(self, direction):
        with open("%s/direction" % self.path, "w") as f:
            f.write(direction)

    def read(self):
        with open("%s/value" % self.path, "r") as f:
            return int(f.read().strip())

    def write(self, value):
        with open("%s/value" % self.path, "w") as f:
            f.write("1" if value else "0")


class PowerLoss:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")

        board = detect_board()
        self.model = config.getchoice(
            "printer_model", {m: m for m in MODEL_PROFILES}, board or "cc1")
        # The pin tables overlap dangerously: the CC2 sensor pin (GPIO 201)
        # powers the bed MCU on a CC1. Never touch the wrong board's pins.
        if (board is not None and self.model != "custom"
                and self.model != board):
            raise config.error(
                "power_loss: printer_model is '%s' but this printer is a "
                "'%s'. Fix or remove printer_model." % (self.model, board))
        profile = MODEL_PROFILES[self.model]

        sensor = config.getint("sensor_gpio", profile["sensor_gpio"],
                               minval=0)
        charge = config.getint("charge_gpio", profile["charge_gpio"],
                               minval=0)
        rail = config.getint("rail_gpio", profile["rail_gpio"], minval=0)
        if sensor is None or charge is None:
            raise config.error(
                "power_loss: printer_model '%s' has no verified default "
                "GPIOs. Set sensor_gpio and charge_gpio explicitly (and "
                "rail_gpio, the supercap-output-to-rail line, so it is "
                "guarded). Wrong pins on a power rail can damage the "
                "board." % self.model)
        if self.model == "cc2":
            logging.warning(
                "power_loss: cc2 GPIOs (sensor=%d charge=%d rail=%d) come "
                "from Elegoo's config. The outage sensor was confirmed by an "
                "unplug test on one CC2; the charge pin is not independently "
                "verified. Check polarity with POWER_LOSS_TEST_READ.",
                sensor, charge, rail)
        if rail is None:
            logging.warning("power_loss: rail_gpio not set; no GPIO is "
                            "guarded against accidental use")
        if sensor == charge:
            raise config.error("power_loss: sensor_gpio and charge_gpio "
                               "must differ")
        # Safety guard: never allow the rail-output pin to be used.
        if rail is not None and rail in (sensor, charge):
            raise config.error(
                "power_loss: GPIO %d is the supercap rail output and "
                "must not be used as the sensor or charge pin" % rail)
        self.sensor_line = sensor
        self.charge_line = charge
        self.rail_line = rail

        tray_macro = config.get("tray_macro", None)
        self.tray_macro_set = tray_macro is not None
        self.tray_macro = (tray_macro if self.tray_macro_set
                           else profile["tray_macro"]).strip()
        self.do_wipe = config.getboolean("wipe", profile["wipe"])
        if self.do_wipe and self.model != "cc1":
            raise config.error(
                "power_loss: the built-in wipe pattern uses CC1 "
                "coordinates and is only allowed with printer_model: cc1. "
                "Use tray_macro to run your own sequence instead.")
        self.poll_interval = config.getfloat("poll_interval", 0.01, above=0.)
        self.debounce_time = config.getfloat("debounce_time", 0.05, minval=0.)
        self.charge_time = config.getfloat("charge_time", 30., minval=0.)
        self.invert_sensor = config.getboolean("invert_sensor", False)
        self.z_hop = config.getfloat("z_hop", 10., minval=0.)
        self.travel_speed = config.getfloat("travel_speed", 3000., above=0.)
        self.homing_override_z_lift = config.getfloat(
            "homing_override_z_lift", 5.)
        self.purge_mm = config.getfloat("purge_mm", 15., minval=0.)
        self.move_temp = config.getfloat("move_temp", 200., minval=0.)
        self.save_path = config.get("save_path", "/data/power_loss_state.json")
        self.save_path_ok = None      # result of the startup writability probe
        self.save_path_error = ""

        self.charge_pin = SysfsGpio(self.charge_line)
        self.charge_pin.set_direction("out")
        self.charge_pin.write(0)  # enabled in klippy:ready

        self.charge_done = False
        self.saved_already = False
        self.start_time = None
        self.read_history = []
        self.read_history_max = 200
        self.prompt_attempts_left = 0
        self.last_checkpoint = None
        self.last_seen_layer = None
        self.outage_since = None      # monotonic time outage first seen
        self.debounce_timer = None
        self.next_level_check = 0.
        self.afc = None               # AFC add-on (drives CANVAS), if loaded
        self.extruder_heater = None
        self.fan = None
        self.print_target = None      # nozzle target while really printing
        self.print_fan = None         # part fan while really printing
        self.z_declared = False       # a resume attempt already set Z

        # Edge events must be requested BEFORE any sysfs export of the
        # sensor line: a GPIO line has one exclusive kernel owner.
        self.event_fd = self._setup_ioctl_event()
        if self.event_fd is not None:
            self.detection_method = "ioctl"
            self.sensor_pin = None
            self.reactor.register_fd(self.event_fd, self._handle_gpio_event)
        else:
            self.detection_method = "polling"
            self.sensor_pin = SysfsGpio(self.sensor_line)
            self.sensor_pin.set_direction("in")
        logging.info("power_loss: detection=%s", self.detection_method)

        self.printer.register_event_handler("klippy:ready", self._handle_ready)
        self.printer.register_event_handler("klippy:disconnect",
                                            self._handle_disconnect)

        reg = self.gcode.register_command
        reg("POWER_LOSS_STATUS", self.cmd_STATUS,
            desc="Show power loss monitor status (RECHECK=1 re-tests "
                 "that the state file location is writable)")
        reg("POWER_LOSS_RESUME", self.cmd_RESUME,
            desc="Resume using the precise instant-of-outage position")
        reg("POWER_LOSS_RESUME_SAFE", self.cmd_RESUME_SAFE,
            desc="Resume from the last completed layer")
        reg("POWER_LOSS_DISCARD", self.cmd_DISCARD,
            desc="Discard saved power loss state")
        reg("POWER_LOSS_TEST_READ", self.cmd_TEST_READ,
            desc="Show recent sensor readings")

    # ------------------------------------------------------------------
    # Detection setup
    # ------------------------------------------------------------------
    def _setup_ioctl_event(self):
        try:
            chip_fd = os.open(GPIO_CHIP_PATH, os.O_RDONLY)
        except OSError as e:
            logging.warning("power_loss: can't open %s: %s", GPIO_CHIP_PATH, e)
            return None
        fd = -1
        try:
            req = struct.pack(_LINEREQ_FMT, self.sensor_line, *[0] * 63,
                              b"power_loss",
                              _LINE_FLAG_INPUT | _LINE_FLAG_EDGE_RISING
                              | _LINE_FLAG_EDGE_FALLING, 0, 1, 0, -1)
            res = fcntl.ioctl(chip_fd, _GET_LINE_IOCTL, req)
            fd = struct.unpack(_LINEREQ_FMT, res)[-1]
            os.set_blocking(fd, False)
            self._read_line_value(fd)    # fall back now if this can't work
            return fd
        except Exception as e:
            logging.warning("power_loss: ioctl edge setup failed (%s); "
                            "falling back to polling", e)
            if fd >= 0:
                os.close(fd)             # free the line for sysfs
            return None
        finally:
            os.close(chip_fd)

    @staticmethod
    def _read_line_value(fd):
        res = fcntl.ioctl(fd, _LINE_GET_VALUES_IOCTL,
                          struct.pack(_LINEVALS_FMT, 0, 1))
        return struct.unpack(_LINEVALS_FMT, res)[0] & 1

    def _read_level(self):
        """Current logical sensor level (0/1), or None on failure."""
        try:
            if self.sensor_pin is not None:
                return self.sensor_pin.read()
            return self._read_line_value(self.event_fd)
        except Exception as e:
            logging.error("power_loss: sensor read failed: %s", e)
            return None

    # ------------------------------------------------------------------
    # State-file location check
    # ------------------------------------------------------------------
    def _probe_save_path(self):
        """Check that a state file can really be written to save_path:
        create, write 4 KiB, fsync and remove a probe file in its
        directory. Sets save_path_ok / save_path_error; never raises."""
        directory = os.path.dirname(os.path.abspath(self.save_path))
        probe = os.path.join(directory, ".power_loss_probe.%d" % os.getpid())
        ok, err = True, ""
        if os.path.isdir(self.save_path):
            ok, err = False, "%s is a directory, not a file" % self.save_path
        elif not os.path.isdir(directory):
            ok, err = False, "directory %s does not exist" % directory
        else:
            try:
                fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                             0o644)
                try:
                    os.write(fd, b"\0" * 4096)
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError as e:
                ok, err = False, "%s in %s" % (e.strerror or e, directory)
            finally:
                try:
                    os.remove(probe)
                except OSError:
                    pass
        self.save_path_ok, self.save_path_error = ok, err
        return ok

    def _save_path_warning(self):
        return ("power_loss: WARNING: cannot write the state file at %s "
                "(%s). A power outage would NOT be saved. Fix the path or "
                "mount, then run POWER_LOSS_STATUS RECHECK=1."
                % (self.save_path, self.save_path_error))

    def _delayed_save_path_warning(self, eventtime):
        # Console clients often aren't connected at klippy:ready, so repeat
        # the warning to the console a little later.
        if self.save_path_ok is False:
            self.gcode.respond_info(self._save_path_warning())
        return self.reactor.NEVER

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _handle_ready(self):
        self.afc = self.printer.lookup_object("AFC", None)
        self.fan = self.printer.lookup_object("fan", None)
        try:
            heaters = self.printer.lookup_object("heaters")
            self.extruder_heater = heaters.lookup_heater("extruder")
        except Exception as e:
            logging.warning("power_loss: no extruder heater: %s", e)
        logging.info("power_loss: CANVAS/AFC %s",
                     "detected" if self.afc is not None else "not present")
        if self._probe_save_path():
            logging.info("power_loss: state file location %s is writable",
                         self.save_path)
        else:
            logging.warning(self._save_path_warning())
            self.reactor.register_timer(self._delayed_save_path_warning,
                                        self.reactor.monotonic() + 10.)
        self.charge_pin.write(1)
        self.start_time = self.reactor.monotonic()
        self.timer = self.reactor.register_timer(self._poll, self.reactor.NOW)
        logging.info("power_loss: charging supercap (%.0fs)", self.charge_time)
        if os.path.exists(self.save_path):
            # No reliable "UI connected" signal, so resend the idempotent
            # prompt a few times during the first ~20s.
            self.prompt_attempts_left = 6
            self.reactor.register_timer(self._show_resume_prompt,
                                        self.reactor.monotonic() + 2.)

    def _handle_disconnect(self):
        try:
            self.charge_pin.write(0)
        except Exception:
            pass
        if self.event_fd is not None:
            try:
                self.reactor.unregister_fd(self.event_fd)
                os.close(self.event_fd)
            except Exception:
                pass
            self.event_fd = None

    def _show_resume_prompt(self, eventtime):
        if self.prompt_attempts_left <= 0 or not os.path.exists(self.save_path):
            return self.reactor.NEVER
        if self.afc is not None and not self.afc.prep_done:
            # CANVAS doesn't know its lanes until PREP has finished.
            return eventtime + 1.
        self.prompt_attempts_left -= 1
        self._respond_action(
            "prompt_begin Interrupted Print",
            "prompt_text A power outage was detected during a print. "
            "Resume precisely, resume from the last completed layer "
            "(safer, repeats part of a layer), or discard?",
            "prompt_footer_button Resume Precise|POWER_LOSS_RESUME",
            "prompt_footer_button Resume Safe|"
            "POWER_LOSS_RESUME_SAFE|primary",
            "prompt_footer_button Discard|POWER_LOSS_DISCARD",
            "prompt_show")
        if self.prompt_attempts_left <= 0:
            return self.reactor.NEVER
        return eventtime + 3.

    def _respond_action(self, *actions):
        # Same output as RESPOND TYPE=command. Written directly because a
        # timer doesn't hold the G-code lock, and current Kalico refuses
        # run_script_from_command() without it.
        for action in actions:
            self.gcode.respond_raw("// action:%s" % action)

    # ------------------------------------------------------------------
    # Polling / event handling
    # ------------------------------------------------------------------
    def _record(self, raw):
        self.read_history.append(raw)
        if len(self.read_history) > self.read_history_max:
            self.read_history.pop(0)

    def _is_outage(self, raw):
        return bool(raw) != self.invert_sensor

    def _poll(self, eventtime):
        if (not self.charge_done and self.start_time is not None
                and eventtime - self.start_time > self.charge_time):
            self.charge_done = True
            logging.info("power_loss: supercap charge complete")

        self._check_layer_change()
        self._track_print_values(eventtime)

        # Edges can get lost, and not every pin is known to deliver them, so
        # the edge tier also reads the level now and then.
        if (not self.saved_already
                and (self.sensor_pin is not None
                     or eventtime >= self.next_level_check)):
            self.next_level_check = eventtime + LEVEL_CHECK_INTERVAL
            raw = self._read_level()
            if raw is not None:
                self._record(raw)
                self._evaluate(eventtime, self._is_outage(raw))
        return eventtime + self.poll_interval

    def _handle_gpio_event(self, eventtime):
        try:
            data = os.read(self.event_fd, _LINEEVENT_SIZE)
            ev_id = struct.unpack(_LINEEVENT_FMT, data)[1]
            raw = 1 if ev_id == _EV_ID_RISING else 0
        except BlockingIOError:
            return
        except Exception as e:
            logging.error("power_loss: event read failed: %s", e)
            return
        self._record(raw)
        if self.saved_already:
            return
        if self._is_outage(raw):
            self._evaluate(eventtime, True)
            if self.outage_since is not None and self.debounce_timer is None:
                self.debounce_timer = self.reactor.register_timer(
                    self._debounce_check,
                    self.reactor.monotonic() + self.debounce_time)
        else:
            self.outage_since = None

    def _evaluate(self, eventtime, outage):
        """Debounce for level reads: outage must persist."""
        if not outage:
            self.outage_since = None
            return
        if self.outage_since is None:
            self.outage_since = eventtime
        if eventtime - self.outage_since >= self.debounce_time:
            self._on_power_loss()

    def _debounce_check(self, eventtime):
        """Edge tier: re-read the level after debounce_time."""
        self.debounce_timer = None
        if self.saved_already or self.outage_since is None:
            return self.reactor.NEVER
        raw = self._read_level()
        # If we can't read the level, trust the edge (fail towards saving).
        if raw is None or self._is_outage(raw):
            self._on_power_loss()
        else:
            self.outage_since = None
        return self.reactor.NEVER

    # ------------------------------------------------------------------
    # State capture
    # ------------------------------------------------------------------
    def _print_state(self):
        try:
            ps = self.printer.lookup_object("print_stats")
            return ps.get_status(self.reactor.monotonic()).get("state")
        except Exception:
            return None

    def _check_layer_change(self):
        try:
            ps = self.printer.lookup_object("print_stats")
            info = ps.get_status(self.reactor.monotonic()).get("info", {})
            layer = info.get("current_layer")
        except Exception:
            return
        if layer is None:
            # A file was (re)loaded: the old checkpoint is another print's.
            self.last_seen_layer = self.last_checkpoint = None
            return
        if layer == self.last_seen_layer:
            return
        self.last_seen_layer = layer
        snap = self._snapshot_position()
        if snap is not None:
            snap["layer"] = layer
            self.last_checkpoint = snap

    def _is_paused(self):
        pr = self.printer.lookup_object("pause_resume", None)
        return pr is not None and bool(pr.is_paused or pr.pause_command_sent)

    def _in_toolchange(self):
        return self.afc is not None and bool(self.afc.in_toolchange)

    def _track_print_values(self, eventtime):
        """Remember nozzle target and fan speed while the print itself is
        running. PAUSE cools the nozzle, and both PAUSE and a CANVAS filament
        change switch the fan off; neither value belongs in the saved state."""
        if self._print_state() != "printing" or self._is_paused():
            return
        if self.extruder_heater is not None:
            self.print_target = self.extruder_heater.target_temp
        if self.fan is not None and not self._in_toolchange():
            self.print_fan = self.fan.get_status(eventtime).get("speed")

    def _parked_state(self, gcode_move):
        """While paused or changing filament the toolhead is away from the
        part. Return the G-code state saved before it left, or None."""
        paused = self._is_paused()
        afc = self.afc
        if (afc is not None and afc.position_saved
                and (paused or afc.in_toolchange)):
            return {"last_position": afc.last_gcode_position,
                    "base_position": afc.base_position,
                    "speed_factor": afc.speed_factor,
                    "extrude_factor": afc.extrude_factor,
                    "absolute_extrude": afc.absolute_extrude}
        pr = self.printer.lookup_object("pause_resume", None)
        if pr is not None and pr.is_paused:
            return gcode_move.saved_states.get("PAUSE_STATE")
        return None

    def _snapshot_position(self):
        snap = {}
        now = self.reactor.monotonic()
        try:
            gm = self.printer.lookup_object("gcode_move")
            parked = self._parked_state(gm)
            if parked is not None:
                pos = [l - b for l, b in zip(parked["last_position"][:4],
                                             parked["base_position"][:4])]
                pos[3] /= parked["extrude_factor"]
                snap["gcode_position"] = pos
                snap["speed_factor"] = parked["speed_factor"] * 60.
                snap["absolute_extrude"] = parked["absolute_extrude"]
            else:
                st = gm.get_status(now)
                snap["gcode_position"] = list(st["gcode_position"])
                snap["speed_factor"] = st.get("speed_factor")
                snap["absolute_extrude"] = st.get("absolute_extrude")
        except Exception:
            logging.exception("power_loss: can't read the G-code position")
            try:
                th = self.printer.lookup_object("toolhead")
                snap["gcode_position"] = list(th.get_position())
            except Exception:
                return None
        try:
            vsd = self.printer.lookup_object("virtual_sdcard")
            snap["file_path"] = vsd.get_status(now).get("file_path")
            snap["file_position"] = vsd.file_position
        except Exception:
            return None
        snap["extruder_target"] = self.print_target
        snap["fan_speed"] = self.print_fan
        if self.afc is not None:
            # Mid-change the loaded lane is meaningless; the resume works out
            # the wanted one from the G-code file instead.
            snap["toolchange"] = self._in_toolchange()
            snap["lane"] = None if snap["toolchange"] else self.afc.current
        return snap

    def _collect_state(self):
        now = self.reactor.monotonic()
        state = {"timestamp": time.time(), "canvas": self.afc is not None}
        try:
            heaters = self.printer.lookup_object("heaters")
            for name in ("extruder", "heater_bed"):
                try:
                    h = heaters.lookup_heater(name)
                    state[name + "_target"] = h.get_temp(now)[1]
                except Exception:
                    pass
        except Exception:
            pass
        try:
            ps = self.printer.lookup_object("print_stats")
            state["print_duration"] = ps.get_status(now).get("print_duration")
        except Exception:
            pass
        try:
            fan = self.printer.lookup_object("fan")
            state["fan_speed"] = fan.get_status(now).get("speed")
        except Exception:
            pass
        state["instant"] = self._snapshot_position()
        state["checkpoint"] = self.last_checkpoint
        return state

    # ------------------------------------------------------------------
    # The outage handler
    # ------------------------------------------------------------------
    def _on_power_loss(self):
        if self.saved_already:
            return
        self.saved_already = True
        self.z_declared = False
        logging.warning("power_loss: OUTAGE DETECTED")

        printing = self._print_state() in ("printing", "paused")
        if printing:
            state = self._collect_state()
            tmp = self.save_path + ".tmp"
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
                try:
                    os.write(fd, json.dumps(state).encode("utf-8"))
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.rename(tmp, self.save_path)  # atomic replace
            except OSError as e:
                logging.error("power_loss: failed to write state: %s", e)
        else:
            logging.info("power_loss: not printing, skipping state save")

        try:
            # Not through G-code: a filament change can hold the G-code lock
            # for minutes, and without the lock Kalico rejects the command.
            self.printer.lookup_object("heaters").turn_off_all_heaters()
        except Exception as e:
            logging.error("power_loss: heaters off failed: %s", e)

        self._protect_filesystems()

    def _protect_filesystems(self):
        """sync, then remount writable ext*/FAT mounts read-only. No
        shutdown: some PMICs here need a physical replug to boot again."""
        try:
            subprocess.call(["sync"])
        except Exception as e:
            logging.error("power_loss: sync failed: %s", e)
        try:
            with open("/proc/mounts") as f:
                mounts = f.readlines()
        except OSError as e:
            logging.error("power_loss: can't read /proc/mounts: %s", e)
            return
        for line in mounts:
            parts = line.split()
            if len(parts) < 4:
                continue
            mountpoint, fstype, options = parts[1], parts[2], parts[3]
            if fstype not in ("ext2", "ext3", "ext4", "vfat", "fat", "exfat"):
                continue
            if "rw" not in options.split(","):
                continue
            try:
                subprocess.call(["mount", "-o", "remount,ro", mountpoint])
                logging.warning("power_loss: remounted %s read-only",
                                mountpoint)
            except Exception as e:
                logging.error("power_loss: remount %s failed: %s",
                              mountpoint, e)

    # ------------------------------------------------------------------
    # Resume
    # ------------------------------------------------------------------
    def _scan_back(self, f, end, tokens, accept):
        """Search backwards from offset end for the last line that starts
        with one of tokens and satisfies accept(line). Yields to the reactor
        between chunks: blocking it for seconds makes the MCUs shut down with
        "Timer too close". Returns the line, or None."""
        while end > 0:
            start = max(0, end - SCAN_CHUNK)
            f.seek(start)
            data = f.read(end - start)
            if start > 0:
                # Leave a partial first line for the next chunk.
                cut = data.find(b"\n") + 1
                if cut == 0:
                    cut = len(data)      # one huge line: not G-code we need
                    end = start
                else:
                    end = start + cut
                data = data[cut:]
            else:
                end = 0
            best = None
            for token in tokens:
                pos = data.rfind(token)
                while pos >= 0 and (best is None or pos > best[0]):
                    bol = data.rfind(b"\n", 0, pos) + 1
                    eol = data.find(b"\n", pos)
                    line = data[pos:eol if eol >= 0 else len(data)]
                    line = line.decode("utf-8", "ignore").strip()
                    if not data[bol:pos].strip() and accept(line):
                        best = (pos, line)
                        break
                    pos = data.rfind(token, 0, pos)
            if best is not None:
                return best[1]
            self.reactor.pause(self.reactor.monotonic() + 0.001)
        return None

    def _derive_extrude_state(self, file_path, file_position):
        """Find the extrude mode (M82/M83) and last absolute E in effect at
        file_position. Returns (last_e, absolute); either is None if the file
        doesn't say."""
        e_re = re.compile(r"[^;]*?\sE(-?[0-9.]+)", re.I)
        move_re = re.compile(r"G(?:[0-3]|92)\s", re.I)
        mode_re = re.compile(r"M8[23]\b", re.I)
        try:
            with open(file_path, "rb") as f:
                mode = self._scan_back(f, file_position,
                                       (b"M82", b"M83", b"m82", b"m83"),
                                       mode_re.match)
                absolute = None if mode is None else mode[2] == "2"
                if absolute is False:
                    return None, False
                line = self._scan_back(
                    f, file_position, (b"G", b"g"),
                    lambda l: move_re.match(l) and e_re.match(l))
                if line is None:
                    return None, absolute
                return float(e_re.match(line).group(1)), absolute
        except (OSError, ValueError) as e:
            logging.error("power_loss: gcode replay failed: %s", e)
            return None, None

    # ------------------------------------------------------------------
    # CANVAS (AFC)
    # ------------------------------------------------------------------
    def _file_tool(self, file_path, file_position):
        """The tool wanted at file_position, as (tool, line). line is the
        T command itself when that is what file_position points at, i.e. the
        file will run it again. Otherwise tool is the last one selected."""
        tool_re = re.compile(r"T(\d+)(?=\s|;|$)", re.I)
        start_re = re.compile(r"PRINT_START\b[^;]*\bTOOL=(\d+)", re.I)
        with open(file_path, "rb") as f:
            f.seek(file_position)
            line = f.readline(4096).decode("utf-8", "ignore")
            line = line.split(";")[0].strip()
            m = tool_re.match(line)
            if m:
                return "T" + m.group(1), line
            line = self._scan_back(
                f, file_position,
                (b"T", b"t", b"PRINT_START", b"print_start"),
                lambda l: tool_re.match(l) or start_re.match(l))
        if line is None:
            return None, None
        m = tool_re.match(line) or start_re.match(line)
        return "T" + m.group(1), None

    def _plan_canvas(self, gcmd, full, pkg):
        """Work out which lane the print needs and check that CANVAS can
        provide it, before anything heats or moves. Returns None when no lane
        is involved, else a dict: lane, command (None if already loaded),
        purge (length, None = firmware default), rerun (the file repeats the
        tool change itself)."""
        afc = self.afc
        if afc is None:
            if full.get("canvas"):
                raise gcmd.error(
                    "power_loss: this print used CANVAS, but CANVAS support "
                    "is not loaded. Set elegoo_canvas = True in cosmos.conf, "
                    "reboot, and resume again.")
            return None
        if not afc.prep_done:
            raise gcmd.error("power_loss: CANVAS is still starting. Wait a "
                             "few seconds and resume again.")
        toolchange, name = pkg.get("toolchange"), pkg.get("lane")
        bypass = afc.get_bypass_state()
        if bypass and not name and not toolchange:
            return None
        if bypass:
            raise gcmd.error("power_loss: this print used CANVAS, but the "
                             "bypass is on. Turn it off and resume again.")

        command, purge, rerun = None, self.purge_mm, False
        if toolchange or "lane" not in pkg:
            tool, line = self._file_tool(pkg["file_path"],
                                         pkg["file_position"])
            name = afc.tool_cmds.get(tool)
            if name is None:
                raise gcmd.error("power_loss: can't tell which CANVAS lane "
                                 "the print needs (tool %s)" % tool)
            command, rerun = line or tool, line is not None
            if toolchange:
                # The colour flush may not have finished: do all of it.
                m = re.search(r"PURGE_LENGTH=([0-9.]+)", line or "", re.I)
                purge = float(m.group(1)) if m else None
        elif name is None:
            # Nothing was loaded: there is no filament to purge either.
            return {"lane": None, "command": None, "purge": 0.,
                    "rerun": False}
        else:
            command = "CHANGE_TOOL LANE=%s" % name

        lane = afc.lanes.get(name)
        if lane is None:
            raise gcmd.error("power_loss: CANVAS lane %s no longer exists"
                             % name)
        loaded = afc.current
        in_toolhead = bool(lane.get_toolhead_pre_sensor_state())
        if loaded is not None and not in_toolhead:
            raise gcmd.error(
                "power_loss: CANVAS lists %s as loaded, but there is no "
                "filament at the toolhead sensor. The outage probably "
                "interrupted a filament change. Run UNSET_LANE_LOADED, check "
                "that the filament is back in the CANVAS, and resume again."
                % loaded)
        if loaded is None and in_toolhead:
            raise gcmd.error(
                "power_loss: there is filament in the toolhead, but CANVAS "
                "doesn't know from which lane. The outage probably "
                "interrupted a filament change. If the filament is gripped "
                "by the extruder, run SET_LANE_LOADED LANE=<its lane>. "
                "Otherwise pull it back out of the toolhead. Then resume "
                "again. This print needs %s." % name)
        if loaded == name:
            command = None
        elif not lane.load_state:
            raise gcmd.error("power_loss: this print needs CANVAS lane %s, "
                             "which is empty. Load it and resume again."
                             % name)
        return {"lane": name, "command": command, "purge": purge,
                "rerun": rerun}

    def _load_lane(self, gcmd, plan, temp):
        """Change to the lane the print needs. Cuts and unloads whatever is
        loaded, then loads and purges, all through AFC."""
        gcmd.respond_info("power_loss: loading CANVAS lane %s..."
                          % plan["lane"])
        # AFC homes Z by itself if it thinks an axis isn't homed, which would
        # drive the nozzle into the part.
        now = self.reactor.monotonic()
        kin = self.printer.lookup_object("toolhead").get_kinematics()
        homed = kin.get_status(now)["homed_axes"]
        if any(axis not in homed for axis in "xyz"):
            raise gcmd.error("power_loss: not all axes are homed, refusing "
                             "to change filament")
        self.afc.error.reset_failure()   # left over from a failed attempt
        # Outside a print AFC changes filament at the lane's material default
        # (PLA 210, PETG 240...). Use the temperature the print was using.
        lanes = list(self.afc.lanes.values())
        lane_temps = [lane.extruder_temp for lane in lanes]
        try:
            if temp:
                for lane in lanes:
                    lane.extruder_temp = temp
            self._run(gcmd, plan["command"])
        finally:
            for lane, lane_temp in zip(lanes, lane_temps):
                lane.extruder_temp = lane_temp
            self.afc.save_vars()
        # AFC reports failures on the console instead of raising.
        if self.afc.error_state or self.afc.current != plan["lane"]:
            raise gcmd.error(
                "power_loss: CANVAS could not load %s, so the print was not "
                "resumed. The saved state is kept and the heaters are still "
                "on. Clear the filament problem and resume again."
                % plan["lane"])

    # ------------------------------------------------------------------
    # Resume sequence
    # ------------------------------------------------------------------
    def _run(self, gcmd, script):
        # Current Kalico wants nested commands run through the command that
        # started them; Klipper and older Kalico have no such method.
        if hasattr(gcmd, "run_script"):
            gcmd.run_script(script)
        else:
            self.gcode.run_script_from_command(script)

    def _firmware_variable(self, name, default=None):
        macro = self.printer.lookup_object("gcode_macro _global_var", None)
        return getattr(macro, "variables", {}).get(name, default)

    def _use_firmware_purge(self):
        """COSMOS's own PURGE macro knows each printer's tray and wiper (the
        CANVAS toolhead on a CC1 wipes differently from the stock one). An
        explicit tray_macro still wins, and a plain CC1 keeps its sequence."""
        return (not self.tray_macro_set
                and (self.model == "cc2" or self.afc is not None)
                and self.printer.lookup_object("gcode_macro PURGE", None)
                is not None)

    def _purge(self, gcmd, length):
        """Purge and wipe at the tray. length None = firmware default.
        Returns True if this left the filament retracted, as PURGE does."""
        if length is not None and length <= 0.:
            return False
        if self._use_firmware_purge():
            gcmd.respond_info("power_loss: purging at the tray...")
            self._run(gcmd, "PURGE" if length is None
                      else "PURGE PURGE_LENGTH=%.1f" % length)
            return True
        if not self.tray_macro:
            # Never purge in place: the nozzle is over the part/bed.
            gcmd.respond_info("power_loss: no tray_macro set, skipping "
                              "purge and wipe")
            return False
        gcmd.respond_info("power_loss: purging at the tray...")
        self._run(gcmd, self.tray_macro)
        self._run(gcmd, "M83")
        self._run(gcmd, "G1 E%.1f F300"
                  % (self.purge_mm if length is None else length))
        self._run(gcmd, "M400")
        if self.do_wipe and self.afc is None:
            lines = ["G1 F9000"]
            for _ in range(4):
                for i in range(8):
                    lines.append("G1 X%d Y%d" % (187 - i * 2,
                                                 265 if i % 2 == 0 else 263))
                lines += ["G1 X187", "G1 Y263"]
            lines.append("M400")
            self._run(gcmd, "\n".join(lines))
        return False

    def _load_file(self, gcmd, path):
        """M23, but also for files in subdirectories and on a USB stick,
        which M23 only finds if with_subdirs is enabled."""
        vsd = self.printer.lookup_object("virtual_sdcard")
        rel = os.path.relpath(path, vsd.sdcard_dirname)
        if os.sep not in rel:
            self._run(gcmd, "M23 %s" % rel)
        else:
            vsd._reset_file()
            vsd._load_file(gcmd, rel, check_subdirs=True)

    def _do_resume(self, gcmd, package_name):
        if not os.path.exists(self.save_path):
            raise gcmd.error("power_loss: no saved state at %s"
                             % self.save_path)
        if self.printer.lookup_object("virtual_sdcard").is_active():
            raise gcmd.error("power_loss: a print is running")
        with open(self.save_path) as f:
            full = json.load(f)

        pkg = full.get(package_name)
        if package_name == "checkpoint" and not pkg:
            gcmd.respond_info("power_loss: no layer checkpoint (outage before "
                              "first layer) -- using precise capture")
            pkg, package_name = full.get("instant"), "instant"
        if not pkg:
            raise gcmd.error("power_loss: no usable position data")

        missing = [k for k in ("gcode_position", "file_path", "file_position")
                   if pkg.get(k) is None]
        if missing:
            raise gcmd.error("power_loss: incomplete '%s' package, missing: %s"
                             % (package_name, ", ".join(missing)))
        if not os.path.exists(pkg["file_path"]):
            raise gcmd.error("power_loss: gcode file not found: %s"
                             % pkg["file_path"])
        with open(pkg["file_path"], "rb") as f:
            f.seek(pkg["file_position"])
            line = f.readline(4096).strip().upper()
        if line.startswith(b"PRINT_START"):
            raise gcmd.error("power_loss: the outage hit while the print was "
                             "still starting, so there is nothing to resume. "
                             "Run POWER_LOSS_DISCARD and start it again.")
        canvas = self._plan_canvas(gcmd, full, pkg)

        gcmd.respond_info("power_loss: resuming from '%s' data" % package_name)
        self.prompt_attempts_left = 0
        self._respond_action("prompt_end")

        x, y, z = pkg["gcode_position"][0:3]

        file_e, absolute = self._derive_extrude_state(
            pkg["file_path"], pkg["file_position"])
        if absolute is None:
            absolute = pkg.get("absolute_extrude", True)
        if file_e is not None:
            e = file_e
        else:
            e = (pkg["gcode_position"][3]
                 if len(pkg["gcode_position"]) > 3 else 0.)

        # The package's own values; older state files only have global ones.
        ext_t = pkg.get("extruder_target") or full.get("extruder_target")
        bed_t = full.get("heater_bed_target")

        # 1. Nozzle to a movement-safe temp (may be stuck to the part).
        gcmd.respond_info("power_loss: heating nozzle before moving...")
        if bed_t:
            self._run(gcmd, "M140 S%.1f" % bed_t)
        if ext_t:
            self._run(gcmd, "M104 S%.1f" % ext_t)
            self._run(gcmd, "TEMPERATURE_WAIT SENSOR=extruder MINIMUM=%.1f"
                      % min(self.move_temp, ext_t))

        # 2. Real X/Y homing. Z is trusted from the save, hop for clearance.
        gcmd.respond_info("power_loss: hop + homing X Y...")
        toolhead = self.printer.lookup_object("toolhead")
        # After a failed attempt the bed has already moved: keep the Z that
        # attempt established instead of declaring the saved one again.
        z_now = toolhead.get_position()[2] if self.z_declared else z
        kin_status = toolhead.get_kinematics().get_status(
            self.reactor.monotonic())
        z_limit = kin_status["axis_maximum"][2] - self.homing_override_z_lift
        if canvas is not None:
            z_limit -= self.afc.z_hop    # lifts again to change filament
        z_up = max(z, min(z + self.z_hop, z_limit))
        self._run(gcmd, "SET_KINEMATIC_POSITION Z=%.3f" % z_now)
        self.z_declared = True
        self._run(gcmd, "G90")
        self._run(gcmd, "G1 Z%.3f F%.0f" % (z_up, self.travel_speed))
        self._run(gcmd, "G28 X Y")

        # [homing_override] lifts by a known amount; fix up.
        z_true = z_up + self.homing_override_z_lift
        self._run(gcmd, "SET_KINEMATIC_POSITION Z=%.3f" % z_true)
        gcmd.respond_info("power_loss: saved_z=%.3f -> declared Z=%.3f "
                          "(verify physically)" % (z, z_true))

        # 3. Full temps, then the right filament, then purge/wipe at the tray.
        if bed_t:
            self._run(gcmd, "M190 S%.1f" % bed_t)
        if ext_t:
            self._run(gcmd, "M109 S%.1f" % ext_t)
        retracted = False
        if canvas is not None and canvas["command"]:
            self._load_lane(gcmd, canvas, ext_t)    # purges too
            retracted = True
            if ext_t:
                self._run(gcmd, "M109 S%.1f" % ext_t)
        elif ext_t:
            retracted = self._purge(
                gcmd, self.purge_mm if canvas is None else canvas["purge"])

        # 4. Travel back (elevated), lower, restore extruder/fan/speed.
        gcmd.respond_info("power_loss: moving to X=%.2f Y=%.2f Z=%.3f"
                          % (x, y, z))
        self._run(gcmd, "G90")
        self._run(gcmd, "G1 X%.3f Y%.3f F%.0f" % (x, y, self.travel_speed))
        self._run(gcmd, "G1 Z%.3f F%.0f" % (z, self.travel_speed / 4.))
        if retracted and not (canvas and canvas["rerun"]):
            # Undo the retract PURGE ends with. If the file repeats the tool
            # change it expects the retracted state and handles it itself.
            self._run(gcmd, "M83")
            self._run(gcmd, "G1 E%.2f F1800"
                      % float(self._firmware_variable("retract_amount", 2.)))

        if absolute:
            self._run(gcmd, "G92 E%.5f" % e)
            self._run(gcmd, "M82")
        else:
            self._run(gcmd, "G92 E0")
            self._run(gcmd, "M83")

        fan = pkg.get("fan_speed")
        if fan is None:
            fan = full.get("fan_speed")
        if fan is not None:
            self._run(gcmd, "M106 S%d" % round(fan * 255))
        sf = pkg.get("speed_factor")
        if sf:
            self._run(gcmd, "M220 S%.1f" % (sf * 100.))
        if ext_t and self._firmware_variable("target_extruder") is not None:
            # Set by PRINT_START, which won't run again. The RESUME macro
            # heats to it, so a later pause would otherwise resume cold.
            self._run(gcmd, "SET_GCODE_VARIABLE MACRO=_global_var "
                      "VARIABLE=target_extruder VALUE=%d" % round(ext_t))

        # 5. Reload file at the saved offset and go.
        self._load_file(gcmd, pkg["file_path"])
        self._run(gcmd, "M26 S%d" % pkg["file_position"])
        gcmd.respond_info("power_loss: resuming print")
        self._run(gcmd, "M24")

        try:
            os.remove(self.save_path)
        except OSError as e:
            logging.error("power_loss: couldn't remove state file: %s", e)
        self.saved_already = False
        self.outage_since = None
        self.z_declared = False

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    def cmd_STATUS(self, gcmd):
        if gcmd.get_int("RECHECK", 0):
            self._probe_save_path()
        gcmd.respond_info(
            "model=%s sensor=GPIO%d charge=GPIO%d rail_guard=%s "
            "charge_done=%s saved=%s pending_resume=%s detection=%s "
            "save_path_writable=%s canvas=%s"
            % (self.model, self.sensor_line, self.charge_line,
               self.rail_line, self.charge_done,
               self.saved_already, os.path.exists(self.save_path),
               self.detection_method, self.save_path_ok,
               self._canvas_status()))
        if self.save_path_ok is False:
            gcmd.respond_info(self._save_path_warning())

    def _canvas_status(self):
        if self.afc is None:
            return "no"
        if not self.afc.prep_done:
            return "starting"
        return "yes(lane=%s)" % self.afc.current

    def cmd_DISCARD(self, gcmd):
        self.prompt_attempts_left = 0
        self._respond_action("prompt_end")
        if os.path.exists(self.save_path):
            os.remove(self.save_path)
            gcmd.respond_info("power_loss: state discarded")
        else:
            gcmd.respond_info("power_loss: no saved state")

    def cmd_RESUME(self, gcmd):
        self._do_resume(gcmd, "instant")

    def cmd_RESUME_SAFE(self, gcmd):
        self._do_resume(gcmd, "checkpoint")

    def cmd_TEST_READ(self, gcmd):
        n = gcmd.get_int("N", 50, minval=1, maxval=self.read_history_max)
        vals = self.read_history[-n:]
        gcmd.respond_info("last %d readings: %s (ones=%d of %d)"
                          % (len(vals), vals, sum(vals), len(vals)))


def load_config(config):
    return PowerLoss(config)
