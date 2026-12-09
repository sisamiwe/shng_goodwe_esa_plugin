#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026     <AUTHOR>                                   <EMAIL>
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  This file implements the GoodWe ESA / Hybrid EMS interface plugin.
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#
#########################################################################

import datetime
import functools
import math
import os
import re
import threading
import time

from lib.model.smartplugin import SmartPlugin

from .goodwe_client import (
    GROUP_ORDER,
    GoodWeModbusClient,
    is_serial_target,
    load_definition,
    normalize,
)

try:
    from .webif import WebInterface
except Exception:  # pragma: no cover - webif is optional (needs cherrypy)
    WebInterface = None


# Register definitions ship with the plugin; the file is selected with the
# `device_type` parameter via this mapping (case-insensitive).
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
DEVICE_DEFINITIONS = {
    "INVERTER": "registers_inverter.yaml",
    "CHARGER": "registers_charger.yaml",
}

# Register ``read_cycle`` tokens in the YAML definitions, e.g. ``"1s"``,
# ``"1min"``, ``"1h"`` or plain numbers (interpreted as seconds). Non-periodic
# markers (``"once"``, ``"if_needed"``) impose no minimum interval.
_READ_CYCLE_RE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(ms|s|min|h)?$", re.IGNORECASE)
_READ_CYCLE_UNITS = {"ms": 0.001, "s": 1.0, "min": 60.0, "h": 3600.0}


def _parse_read_cycle(value):
    """Convert a register ``read_cycle`` token to its interval in seconds.

    Returns ``None`` for missing, non-periodic (``once``/``if_needed``) or
    unparsable values, meaning no minimum-interval constraint applies.
    """
    if value is None:
        return None
    match = _READ_CYCLE_RE.match(str(value).strip())
    if match is None:
        return None
    number = float(match.group(1).replace(",", "."))
    unit = (match.group(2) or "s").lower()
    return number * _READ_CYCLE_UNITS[unit]


class RegisterInfo:
    """Adapter that exposes a normalized register dict with attribute access.

    `goodwe_client.py` keeps every register as a plain dictionary; the web
    interface expects the attributes of the previous `Register` dataclass
    (`name`, `register`, `type`, `scale`, `unit`, `writable`, `minimum`,
    `maximum`). This thin wrapper bridges both shapes without touching the
    generic client.
    """

    __slots__ = ("key", "reg")

    def __init__(self, key, reg):
        self.key = key
        self.reg = reg

    @property
    def name(self):
        return self.reg.get("name", self.key)

    @property
    def register(self):
        return self.reg.get("addr")

    @property
    def type(self):
        return self.reg.get("type")

    @property
    def scale(self):
        return self.reg.get("scale", 1)

    @property
    def unit(self):
        return self.reg.get("unit") or ""

    @property
    def group(self):
        return self.reg.get("group") or "other"

    @property
    def min_read_cycle(self):
        """Minimum read interval (seconds) defined in the register YAML.

        ``None`` when the register has no (periodic) ``read_cycle``.
        """
        return _parse_read_cycle(self.reg.get("read_cycle"))

    @property
    def writable(self):
        # The generic client only writes single-word registers.
        return (
            self.reg.get("access") == "RW"
            and not self.reg.get("protected")
            and self.reg.get("len", 1) == 1
        )


class GoodWeESA(SmartPlugin):
    """Main class of the GoodWe ESA / Hybrid EMS plugin.

    The register map is described by a YAML definition selected with the
    ``device_type`` parameter (``INVERTER`` -> ``registers_inverter.yaml``,
    ``CHARGER`` -> ``registers_charger.yaml``) and used by the generic
    ``GoodWeModbusClient`` from ``goodwe_client.py``. Items reference
    a register with the attribute ``goodwe_register`` (the register name from
    the YAML). Reading and item updates run on **separate cadences**: every
    readable register is refreshed on the bus at least every ``poll_cycle``
    seconds (and at least as often as the fastest item bound to it), but never
    faster than the register's own ``read_cycle`` minimum; the client plans the
    due registers into the minimum number of Modbus blocks. Each item, however,
    is only pushed the (cached) value on its own ``goodwe_read_cycle``, so a
    slow item does not slow down the register reads and vice versa. With
    ``read_all_at_init`` one initial pass reads and fills
    everything. Writing is done back through the generic client for items
    flagged ``goodwe_write``.
    """

    PLUGIN_VERSION = "0.9.0"
    ALLOW_MULTIINSTANCE = True

    def __init__(self, sh=None, **kwargs):
        # Call init code of parent class (SmartPlugin)
        super().__init__()

        self._lock = threading.RLock()
        self.client = None
        self._connected = False
        self._last_error = ""

        self._host = self.get_parameter_value("host")
        self._port = self.get_parameter_value("port")
        self._unit_id = self.get_parameter_value("unit_id")
        self._timeout = self.get_parameter_value("timeout")
        self._poll_cycle = self.get_parameter_value("poll_cycle")
        self._read_all_at_init = self.get_parameter_value("read_all_at_init")
        self._read_after_write_delay = self.get_parameter_value("read_after_write_delay")
        self._reconnect_cycle = self.get_parameter_value("reconnect_cycle")
        self._device_type = (self.get_parameter_value("device_type") or "").strip().upper()

        if self._poll_cycle < 1:
            self._poll_cycle = 1
        self._cycle = self._poll_cycle
        # per-register read interval / next read time (built in run())
        self._reg_cycle = {}
        self._reg_next = {}

        self._pause_item_path = self.get_parameter_value("pause_item")

        self._definition_file = DEVICE_DEFINITIONS.get(self._device_type)
        self._definition = None
        self._infos = {}
        self._group_order = []
        self._group_labels = {}
        if self._definition_file is None:
            self.logger.error(
                "Unbekannter device_type '{}' (erlaubt: {})".format(
                    self._device_type, ", ".join(sorted(DEVICE_DEFINITIONS))
                )
            )
            self._init_complete = False
            return
        if not self._load_definition(self._definition_file):
            self._init_complete = False
            return

        if WebInterface is not None:
            self.init_webinterface(WebInterface)

        self._init_complete = True

    # ------------------------------------------------------------------
    # register definition
    # ------------------------------------------------------------------

    def _load_definition(self, definition_file):
        """Load and normalize the register definition for the resolved file.

        ``definition_file`` is the plugin-local definition filename selected from
        :data:`DEVICE_DEFINITIONS` by ``device_type``. Only the register
        description is prepared here (so `parse_item` and the web interface can
        use it); the ``GoodWeModbusClient`` itself is created later in
        :meth:`run` via :meth:`_create_client`.
        """
        path = os.path.join(PLUGIN_DIR, definition_file)
        try:
            self._definition = load_definition(path)
            normalized = normalize(self._definition)
        except Exception as exc:  # noqa: BLE001 - file/parse errors
            self._definition = None
            self.logger.error(
                "Registerdefinition '{}' konnte nicht geladen werden: {}".format(
                    definition_file, exc
                )
            )
            return False

        regs = normalized.get("registers", {})
        self._infos = {name: RegisterInfo(name, reg) for name, reg in regs.items()}

        labels = dict(normalized.get("groups", {}))
        present = {reg.get("group") or "other" for reg in regs.values()}
        order = [g for g in GROUP_ORDER if g in present]
        order += sorted(present - set(GROUP_ORDER))
        self._group_order = order
        self._group_labels = {g: labels.get(g, g) for g in order}
        self.logger.info(
            "{} Register aus '{}' geladen".format(len(regs), os.path.basename(path))
        )
        return True

    def _create_client(self):
        """Instantiate the generic GoodWe modbus client (called from run()).

        Only Modbus TCP is supported; a serial (RTU) target is rejected.
        """
        if self._definition is None:
            return False
        if is_serial_target(self._host):
            self.logger.error(
                "Serielle Zielangabe '{}' wird nicht unterstuetzt - nur Modbus TCP".format(
                    self._host
                )
            )
            return False
        self.client = GoodWeModbusClient(
            self._host,
            port=self._port,
            device_id=self._unit_id,
            definition=self._definition,
            timeout=self._timeout,
        )
        return True

    # ------------------------------------------------------------------
    # plugin lifecycle
    # ------------------------------------------------------------------

    def run(self):
        """Run method for the plugin: create the client, connect, start polling."""
        self.logger.dbghigh("Methode 'run()' aufgerufen")

        # The generic modbus client is instantiated here (not in __init__).
        if not self._create_client():
            self.logger.error("Client konnte nicht erstellt werden - Plugin startet nicht")
            return

        self.connect()
        self.alive = True

        # plan how often each register is read on the bus (>= poll_cycle) and
        # derive the central bus tick from that; item updates stay on their own
        # per-item cycle.
        self._build_read_schedule()

        # Startup: read_all_at_init does one full read and fills every item;
        # otherwise the registers are armed and read by the schedule while the
        # items only update once their own cycle elapses.
        self._initial_fill()

        # single poll job: refresh the due registers, then update the due items
        self.scheduler_add(self.get_fullname() + "_poll", self.poll_device, cycle=self._cycle)

        if self._reconnect_cycle > 0:
            self.scheduler_add("reconnect", self._reconnect, cycle=self._reconnect_cycle)

        # let the plugin change the state of pause_item
        if self._pause_item:
            self._pause_item(False, self.get_fullname())

    def _build_read_schedule(self):
        """Plan the bus read interval for every readable register.

        Reading runs on its own cadence, decoupled from the item updates:

        - every register bound to a readable item is read **at least** every
          ``poll_cycle`` seconds and **at least** as often as the fastest item
          bound to it (so those items always see a value read within their
          cycle), but
        - **never faster** than the register's ``read_cycle`` minimum.

        The central bus tick ``self._cycle`` is the smallest resulting register
        interval, so every due register is picked up in time.
        """
        fastest = {}  # register name -> fastest readable item cycle
        # Use the SmartPlugin item API filter to get only the readable, register-
        # bound items (the optional pause item has no ``readable`` key and is
        # excluded by the framework filter automatically).
        for item in self.get_item_list("readable", True):
            entry = self.get_item_config(item)
            if entry["cycle"] > 0:
                name = entry["name"]
                if name not in fastest or entry["cycle"] < fastest[name]:
                    fastest[name] = entry["cycle"]

        reg_cycle = {}
        for name, item_cycle in fastest.items():
            info = self._infos.get(name)
            floor = info.min_read_cycle if info is not None else None
            interval = min(self._poll_cycle, item_cycle)
            if floor is not None:
                interval = max(interval, floor)
            reg_cycle[name] = max(1.0, interval)

        self._reg_cycle = reg_cycle
        if reg_cycle:
            self._cycle = max(1, int(min(reg_cycle.values())))
        else:
            self._cycle = self._poll_cycle
        self.logger.info(
            "Lesezyklus {} s ueber {} Register (poll_cycle {} s, "
            "kuerzestes Register-Intervall {} s)".format(
                self._cycle,
                len(reg_cycle),
                self._poll_cycle,
                round(min(reg_cycle.values())) if reg_cycle else "n/a",
            )
        )

    def stop(self):
        """Stop method for the plugin: disconnect and remove all jobs."""
        self.logger.dbghigh("Methode 'stop()' aufgerufen")
        self.alive = False

        if self._pause_item:
            self._pause_item(True, self.get_fullname())

        # this stops all schedulers the plugin has started
        self.scheduler_remove_all()

        self.disconnect()

    def parse_item(self, item):
        """Parse an item, binding it to a register via `goodwe_register`.

        The plugin-specific configuration is stored with the SmartPlugin method
        ``add_item()`` (as ``config_data``) and read back with
        ``get_item_config()``.

        :param item: the item to process
        :return: callback function to be called on item updates
        """
        # check for pause item
        if self._pause_item_path and item.property.path == self._pause_item_path:
            self.logger.debug("pause item '{}' registriert".format(item))
            self._pause_item = item
            self.add_item(item, updating=True)
            return self.update_item

        if not self.has_iattr(item.conf, "goodwe_register"):
            return

        if not self._infos:
            self.logger.warning(
                "Keine Registerdefinition geladen - Item '{}' ignoriert".format(item)
            )
            return

        name = str(self.get_iattr_value(item.conf, "goodwe_register")).strip()
        info = self._infos.get(name)
        if info is None:
            self.logger.warning(
                "Item '{}': unbekanntes Register '{}' - Item wird ignoriert".format(item, name)
            )
            return

        # goodwe_read_cycle is typed as int by SmartHomeNG. 0 means "default":
        # the item then uses the plugin poll_cycle as its update interval.
        raw_cycle = self.get_iattr_value(item.conf, "goodwe_read_cycle", 0) or 0
        cycle = raw_cycle if raw_cycle > 0 else self._poll_cycle

        # An item must not be polled faster than the minimum interval
        # (``read_cycle``) of the bound register. This applies both to an
        # explicitly set goodwe_read_cycle and to the poll_cycle default, so a
        # slow register (e.g. "1h") is never written to its item on every tick.
        min_cycle = info.min_read_cycle
        if min_cycle is not None and cycle < min_cycle:
            new_cycle = max(1, math.ceil(min_cycle))
            if raw_cycle > 0:
                self.logger.warning(
                    "Item '{}': Lesezyklus {} s ist kuerzer als der in der "
                    "Registerdefinition '{}' vorgegebene Mindestzyklus ({:g} s) - "
                    "Zyklus auf {} s erhoeht".format(item, raw_cycle, name, min_cycle, new_cycle)
                )
            else:
                self.logger.dbghigh(
                    "Item '{}': Default-Lesezyklus {} s auf den Mindestzyklus des "
                    "Registers '{}' ({:g} s) erhoeht".format(item, cycle, name, min_cycle)
                )
            cycle = new_cycle

        writable = bool(self.get_iattr_value(item.conf, "goodwe_write", False))
        if writable and not info.writable:
            self.logger.warning(
                "Item '{}': Register '{}' ist schreibgeschuetzt - Schreibvorgaenge werden "
                "ignoriert".format(item, name)
            )
            writable = False

        entry = {
            "name": name,
            "cycle": cycle,
            "nexttime": 0.0,
            "writable": writable,
            "readable": not info.reg.get("no_read"),
            "raw": bool(self.get_iattr_value(item.conf, "goodwe_raw", False)),
            "read_after_write": writable
            and bool(self.get_iattr_value(item.conf, "goodwe_read_after_write", False)),
        }
        if not entry["readable"] and not writable:
            self.logger.warning(
                "Item '{}': Register '{}' ist schreibgeschuetzt (no_read) und goodwe_write "
                "ist deaktiviert - Item wird nie aktualisiert".format(item, name)
            )

        self.add_item(item, entry, updating=True)
        return self.update_item

    def parse_logic(self, logic):
        """Default plugin parse_logic method (no logic parameters used)."""

    # ------------------------------------------------------------------
    # item helpers (built on the SmartPlugin item API: add_item / get_item_config)
    #
    # NOTE: get_item_config() returns the *live* reference to the dict stored in
    # the framework's ``_plg_item_dict`` (add_item() keeps ``dict(config_data)``).
    # The scheduling state below (``entry["nexttime"]``) is therefore mutated in
    # place on purpose - those changes persist for the lifetime of the item and
    # are seen by every later get_item_config() call.
    # ------------------------------------------------------------------

    def get_bound_items(self):
        """Return the items bound to a register.

        ``get_item_list()`` already returns every item this plugin registered
        (the framework calls ``add_item(..., updating=True)`` for each item whose
        ``parse_item`` returned a callback) - that also includes the optional
        pause item, which carries an empty ``config_data``. This helper filters to
        the items that actually reference a register, i.e. those added by
        :meth:`add_item` with a ``config_data`` containing ``name`` (read back via
        :meth:`get_item_config`).
        """
        return [
            item
            for item in self.get_item_list()
            if self.get_item_config(item).get("name")
        ]

    def update_item(self, item, caller=None, source=None, dest=None):
        """Write the changed item value to the inverter / charger.

        :param item:   item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest:   if given it represents the dest
        """
        # check for pause item
        if self._pause_item and item is self._pause_item:
            if caller != self.get_shortname():
                self.logger.debug("pause item changed to {}".format(item()))
                if item() and self.alive:
                    self.stop()
                elif not item() and not self.alive:
                    self.run()
            return

        entry = self.get_item_config(item)
        if not entry.get("writable"):
            return

        # only react when the plugin runs and the change came from outside
        if not self.alive or caller == self.get_fullname():
            return

        self.logger.info(
            "update_item: '{}' wurde ausserhalb des Plugins durch '{}' geaendert".format(
                item.property.path, self.callerinfo(caller, source)
            )
        )
        self.write_register(entry["name"], item(), verify=entry["read_after_write"])

    def poll_device(self):
        """Bus poll: refresh the due registers and update the due items.

        This method is called by the single scheduler job set up in run().
        """
        self._poll()

    # ------------------------------------------------------------------
    # connection handling
    # ------------------------------------------------------------------

    def connect(self):
        """Open the connection to the device. Returns True on success."""
        if self.client is None:
            return False
        try:
            ok = self.client.open()
        except Exception as exc:  # noqa: BLE001 - transport errors
            self._connected = False
            self._last_error = str(exc)
            self.logger.warning("GoodWe Verbindungsfehler: {}".format(exc))
            return False

        self._connected = bool(ok)
        if self._connected:
            self._last_error = ""
            self.logger.info(
                "Verbunden mit GoodWe {}:{} (Unit-ID {})".format(
                    self._host, self._port, self._unit_id
                )
            )
        else:
            self._last_error = "Verbindung zu {}:{} fehlgeschlagen".format(
                self._host, self._port
            )
            self.logger.warning(self._last_error)
        return self._connected

    def disconnect(self):
        """Close the connection to the device."""
        if self.client is not None:
            try:
                self.client.close()
            except Exception:  # noqa: BLE001
                pass
        self._connected = False

    def _ensure_client(self):
        if not self.alive:
            return False
        if self.client is not None and self._connected:
            return True
        return self.connect()

    def _reconnect(self):
        if self.alive and not self._connected:
            self.connect()

    # ------------------------------------------------------------------
    # reading (registers refresh on the bus schedule, items update on their own
    # cycle)
    # ------------------------------------------------------------------

    def _readable_entries(self):
        """Return ``[(item, entry), ...]`` of all bound, readable items.

        Uses the SmartPlugin item API filter (``get_item_list``) instead of
        iterating every bound item and checking ``config_data['readable']`` by
        hand.
        """
        return [
            (item, self.get_item_config(item))
            for item in self.get_item_list("readable", True)
        ]

    def _initial_fill(self):
        """Prime the cache and arm the register / item schedules on startup.

        With ``read_all_at_init`` one pass reads **all** readable registers and
        writes every item immediately; the registers are then armed for their
        next read. Otherwise the registers are armed to be read by the schedule
        and the items only update once their own cycle elapses.
        """
        now = time.monotonic()
        # arm the registers: immediately for the first scheduled read, or after
        # one interval when read_all_at_init has already primed the cache.
        self._reg_next = {
            name: (now + interval) if self._read_all_at_init else now
            for name, interval in self._reg_cycle.items()
        }
        if self._read_all_at_init:
            # read_all() fills client.data / client.data_raw itself
            self._bus_read(lambda: self.client.read_all())
        for item, entry in self._readable_entries():
            if self._read_all_at_init:
                self._write_item(item, entry)
            entry["nexttime"] = now + entry["cycle"]

    def _poll(self):
        """Bus tick: refresh the registers that are due, then update due items.

        Register reads and item updates run on separate schedules. A register is
        read once its ``self._reg_cycle`` has elapsed (at least every
        ``poll_cycle``); a failed read leaves it due so it is retried on the next
        tick. Items are only pushed the (cached) value once their own
        ``goodwe_read_cycle`` has elapsed.
        """
        if not self.alive:
            return
        now = time.monotonic()

        due_regs = [name for name, nxt in self._reg_next.items() if now >= nxt]
        if due_regs and self._bus_read(lambda: self.client.read_names(due_regs)) is not None:
            for name in due_regs:
                self._reg_next[name] = now + self._reg_cycle[name]

        for item, entry in self._readable_entries():
            # ``entry`` is the live config_data reference (see item helpers note);
            # writing ``nexttime`` here persists it for the item's lifetime.
            nexttime = entry.get("nexttime")
            if not nexttime:
                # not armed yet (item appeared after startup) -> arm it
                entry["nexttime"] = now + entry["cycle"]
            elif now >= nexttime:
                entry["nexttime"] = now + entry["cycle"]
                self._write_item(item, entry)

    def _bus_read(self, read):
        """Execute a bus read under lock with connection handling.

        :param read: callable invoking the client read method
        :return: the read result (``(decoded, raw)``) or ``None`` on error
        """
        with self._lock:
            if not self._ensure_client():
                return None
            try:
                result = read()
            except Exception as exc:  # noqa: BLE001 - transport errors
                self._connected = False
                self._last_error = str(exc)
                self.logger.warning("GoodWe Lesefehler: {}".format(exc))
                return None
            if result is None:
                self._connected = False
                self._last_error = "Lesen fehlgeschlagen (Verbindungsfehler)"
                return None
            return result

    def _write_item(self, item, entry):
        """Push the client-cached value (decoded or raw) of one item to the item."""
        if self.client is None:
            return
        source = self.client.data_raw if entry["raw"] else self.client.data
        if entry["name"] in source:
            self._set_item_value(item, source[entry["name"]])

    def _update_item_now(self, item, name):
        """Force a single item update (used after a write / read back)."""
        entry = self.get_item_config(item)
        if not entry.get("readable") or entry.get("name") != name:
            return
        entry["nexttime"] = time.monotonic() + entry["cycle"]
        self._write_item(item, entry)

    def _set_item_value(self, item, value):
        """Update an item with the plugin as caller to avoid write-back loops."""
        try:
            item(value, self.get_fullname())
        except Exception:  # noqa: BLE001
            self.logger.exception("Item '{}' konnte nicht aktualisiert werden".format(item))

    # ------------------------------------------------------------------
    # writing
    # ------------------------------------------------------------------

    def write_register(self, register, value, verify=None):
        """Write a value to a register and optionally schedule a read back.

        The generic client validates the value against the register
        definition (enum, range, access) and raises ``ValueError`` for
        rejected writes.

        When ``verify`` is True (item attribute ``goodwe_read_after_write``), a
        one-shot scheduler job reads back only this register after
        ``read_after_write_delay`` seconds to confirm the write. If ``verify`` is
        None it is derived from the bound items of the register.

        Returns True on success.
        """
        name = str(register)
        info = self._infos.get(name)
        if info is None:
            self.logger.warning(
                "write_register: unbekanntes Register '{}'".format(name)
            )
            return False
        if not info.writable:
            self.logger.warning(
                "write_register: Register '{}' ({}) ist schreibgeschuetzt".format(
                    name, info.register
                )
            )
            return False

        with self._lock:
            if not self._ensure_client():
                return False
            try:
                ok = self.client.write(name, value)
            except ValueError as exc:
                self.logger.warning("write_register: {}".format(exc))
                return False
            except Exception as exc:  # noqa: BLE001 - transport errors
                self._connected = False
                self._last_error = str(exc)
                self.logger.warning("GoodWe Schreibfehler: {}".format(exc))
                return False

        if not ok:
            self._last_error = "Schreibfehler bei Register {}".format(info.register)
            self.logger.warning(self._last_error)
            return False

        self.logger.info(
            "{} = {} {} in Register {} ({}) geschrieben".format(
                name, value, info.unit or "", info.register, info.name
            )
        )

        if verify is None:
            verify = self._should_verify(name)
        if verify and self._read_after_write_delay > 0:
            self.scheduler_add(
                "read_back_" + name,
                functools.partial(self._read_back, name),
                next=datetime.datetime.now()
                + datetime.timedelta(seconds=self._read_after_write_delay),
            )
        return True

    def _should_verify(self, name):
        """True if any item bound to ``name`` requests read_after_write."""
        for item in self.get_bound_items():
            entry = self.get_item_config(item)
            if entry["name"] == name and entry.get("read_after_write"):
                return True
        return False

    def _read_back(self, name):
        """Read a single register back after a write."""
        name = str(name)
        info = self._infos.get(name)
        if info is None or not self.alive:
            return
        if info.reg.get("no_read"):
            return
        with self._lock:
            if not self._ensure_client():
                return
            try:
                result = self.client.read_names([name])
            except Exception:  # noqa: BLE001 - transport errors
                return
        if result is None:
            return

        for item in self.get_bound_items():
            if self.get_item_config(item)["name"] == name:
                self._update_item_now(item, name)

    # ------------------------------------------------------------------
    # plugin interface (web interface / plugin functions)
    # ------------------------------------------------------------------

    def get_register_values(self):
        """Return a snapshot copy of the decoded values cache of the generic client.

        A copy is returned so web-interface/other threads can iterate it safely
        while the poll thread keeps mutating the client's live ``data`` dict.
        """
        return dict(self.client.data) if self.client is not None else {}

    def get_register_raw_values(self):
        """Return a snapshot copy of the raw values cache of the generic client."""
        return dict(self.client.data_raw) if self.client is not None else {}

    def get_register_infos(self):
        """Return the description of all known registers."""
        return self._infos

    def get_categories(self):
        """Return the register groups in their configured order."""
        return list(self._group_order)

    def get_category_labels(self):
        return dict(self._group_labels)

    def get_category_registers(self, category):
        """Return the register names of one group."""
        return [name for name, info in self._infos.items() if info.group == category]

    def get_status(self):
        """Return the connection status for the web interface."""
        return {
            "connected": self._connected,
            "alive": self.alive,
            "host": self._host,
            "port": self._port,
            "unit_id": self._unit_id,
            "definition": self._definition_file,
            "device_type": self._device_type,
            "poll_cycle": self._poll_cycle,
            "read_cycle": self._cycle,
            "last_error": self._last_error,
            "item_count": len(self.get_bound_items()),
            "register_count": len(self.get_register_values()),
        }

    def read_register(self, register):
        """Plugin function: read a single register and return its value.

        ``client.read_names()`` updates the client value caches itself.
        """
        name = str(register)
        if name not in self._infos:
            return None
        if self._infos[name].reg.get("no_read"):
            return None
        result = self._bus_read(lambda: self.client.read_names([name]))
        if not result:
            return None
        decoded, _raw = result
        return decoded.get(name)

    def read_register_by_number(self, register):
        """Plugin function: read a register by its Modbus number (address).

        The number is mapped to the register defined in the loaded definition
        (exact start address, otherwise a register covering that address) and
        read via the generic client, which validates access (``no_read`` is
        rejected) and refreshes the value caches. Returns the decoded value or
        ``None`` when the address is unknown, not readable or on a bus error.
        """
        try:
            number = int(str(register).strip(), 0)
        except (TypeError, ValueError):
            self.logger.warning(
                "read_register_by_number: ungueltige Registernummer '{}'".format(register)
            )
            return None
        with self._lock:
            if not self._ensure_client():
                return None
            try:
                return self.client.read_register_by_number(number)
            except ValueError as exc:
                self.logger.warning("read_register_by_number: {}".format(exc))
                return None
            except Exception as exc:  # noqa: BLE001 - transport errors
                self._connected = False
                self._last_error = str(exc)
                self.logger.warning("GoodWe Lesefehler: {}".format(exc))
                return None
