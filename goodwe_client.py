#!/usr/bin/env python3
"""Universeller Modbus-Bibliotheksclient für GoodWe-Geräte (Inverter & Wallbox).

Voraussetzung: ``pip install pymodbus ruamel.yaml`` (für serielle Geräte zusätzlich ``pyserial``)

Dieses Modul ist die **Bibliothek** (genutzt vom SmartHomeNG-Plugin
``goodwe``): ``GoodWeModbusClient`` liest/schreibt Register anhand
einer YAML/JSON-Registerdefinition und hält die letzten Werte in ``data``
(dekodiert) und ``data_raw`` (Rohwerte) bereit.

Das zugehörige **CLI-Werkzeug** (status/summary/get/set/dump/scan/...) liegt in
``goodwe_cli.py``::

    python goodwe_cli.py 192.168.2.18 --unit 247 --registers registers_inverter.yaml status

Aufbau des Moduls
-----------------
1. Konstanten                     – Standardwerte und Grenzen
2. Registerdefinition             – Laden (``load_definition``) und Prüfen (``normalize``)
3. Dekodieren / Kodieren          – ``decode_register`` / ``encode_value`` und Helfer
4. ``ModbusTransport``            – niedrige Ebene: Verbindung, robuste Roh-Blockzugriffe
5. ``GoodWeModbusClient``         – hohe Ebene: Register per Name lesen/schreiben, Blöcke planen
"""

from __future__ import annotations

import copy
import json
import logging
import re
import struct
import threading
from typing import Any, Callable

_LOGGER = logging.getLogger(__name__)

# ======================================================================
# 1. Konstanten
# ======================================================================

DEFAULT_PORT = 502
DEFAULT_UNIT = 247
DEFAULT_BAUD = 9600
DEFAULT_TIMEOUT = 2.0

#: Modbus-Fehlercode "illegal data address": nur dieser sperrt eine Adresse dauerhaft
ILLEGAL_DATA_ADDRESS = 2

#: max. Register pro zusammenhängendem Leseblock
MAX_SPAN = 60
#: Adresslücken bis zu dieser Größe werden in denselben Block mitgelesen
MAX_GAP = 4
#: max. Größe eines Bereichs für den ``dump``-Befehl
MAX_DUMP_SPAN = 400

#: Typische "kein Wert"-Muster je Registertyp
NULL_SENTINELS = {'U16': 0xFFFF, 'S16': -0x8000, 'U32': 0xFFFFFFFF, 'S32': -0x80000000, 'U64': 0xFFFFFFFFFFFFFFFF}

#: Anzeigereihenfolge der Registergruppen (unbekannte Gruppen folgen sortiert)
GROUP_ORDER = [
    'info',
    'status',
    'pv',
    'grid',
    'load',
    'battery',
    'bms',
    'bms2',
    'measure',
    'energy',
    'meter',
    'temps',
    'dc_bus',
    'config',
    'reservation',
    'control',
    'faults',
    'diag',
    'comm',
    'clock',
    'record',
    'generator',
    'parallel',
    'bms_ac',
    'bms_raw',
    'bms2_raw',
    'upgrade',
    'alarms',
    'other',
]

#: Registerlänge in Wörtern, falls die Definition sie nicht angibt
DEFAULT_LEN = {'U32': 2, 'S32': 2, 'FLOAT': 2, 'U64': 4, 'TIME': 3}

#: Kandidaten und Testadressen für die Unit-ID-Erkennung (Wallbox / Inverter)
SCAN_DEVICE_IDS = (247, 1, 2, 3, 0, 255)
SCAN_PROBE_ADDRESSES = (10017, 35187)


# ======================================================================
# 2. Registerdefinition: Laden und Normalisieren
# ======================================================================


def load_definition(path: str) -> dict[str, Any]:
    """Eine Registerdefinition aus einer YAML- oder JSON-Datei laden.

    Dateien mit der Endung ``.yaml``/``.yml`` werden mit ruamel.yaml gelesen,
    alle anderen als JSON.

    :param path: Pfad zur Definitionsdatei
    :return: rohe Definitionsdaten (Dict mit ``registers``, optional
    ``groups``, ``enums``, ``bitfields``, ``blocks``, ``summary``,
    ``default_groups``)
    :raises FileNotFoundError: wenn die Datei nicht existiert
    :raises ValueError: bei ungueltiger YAML-/JSON-Syntax

    """
    with open(path, encoding='utf-8') as fh:
        if path.lower().endswith(('.yaml', '.yml')):
            from ruamel.yaml import YAML

            return YAML(typ='safe').load(fh)
        return json.load(fh)


def normalize(defn: dict[str, Any]) -> dict[str, Any]:
    """Eine Rohdefinition pruefen und aufloesen.

    Ergaenzt Register-Defaults (``len``/``scale``/``access``/``null``), loest
    ``enum``-/``bits``-Referenzen auf die Bloecke ``enums``/``bitfields`` auf
    und validiert:

    - kein ``no_read``-Register darf in einem festen Leseblock liegen,
    - jede ``summary``-Referenz muss ein bekanntes Register nennen.

    :param defn: rohe Definition (z. B. aus :func:`load_definition`)
    :return: neue, gepruefte Definition mit vollstaendig geparsten
    Registern; die Vorlage wird nicht veraendert
    :raises ValueError: bei Block/no_read-Konflikt oder unbekanntem
    ``summary``-Register
    :raises KeyError: bei Registern ohne Pflichtfeld ``type`` oder ``addr``

    """
    defn = copy.deepcopy(defn)
    enums = {k: {int(a): b for a, b in v.items()} for k, v in defn.get('enums', {}).items()}
    bitfields = defn.get('bitfields', {})
    nulls = defn.get('null_values', NULL_SENTINELS)

    regs = {
        name: _normalize_register(name, reg, enums, bitfields, nulls) for name, reg in defn.get('registers', {}).items()
    }

    blocks = defn.get('blocks', [])
    _check_no_read_in_blocks(regs, blocks)
    for name in defn.get('summary', []):
        if name not in regs:
            raise ValueError(f"summary: unbekanntes Register '{name}'")

    defn['registers'] = regs
    return defn


def _normalize_register(
    name: str,
    reg: dict[str, Any],
    enums: dict[str, dict[int, str]],
    bitfields: dict[str, list[str]],
    nulls: dict[str, int],
) -> dict[str, Any]:
    """Defaults fuer ein Register ergaenzen und Referenzen aufloesen.

    :param name: Registernamen (wird als Feld ``name`` eingetragen)
    :param reg: rohe Registerbeschreibung; wird in-place ergaenzt
    :param enums: Enums-Tabelle (Referenzname -> {Rohwert: Label})
    :param bitfields: Bitfelder-Tabelle (Referenzname -> Bitnamen-Liste)
    :param nulls: Nullmuster je Registertyp
    :return: dieselbe, ergaenzte Registerbeschreibung

    """
    reg['name'] = name
    reg.setdefault('len', DEFAULT_LEN.get(reg['type'], 1))
    reg.setdefault('scale', 1)
    reg.setdefault('access', 'RO')
    reg.setdefault('null', nulls.get(reg['type']))

    if isinstance(reg.get('enum'), str):
        reg['enum'] = enums.get(reg['enum'], {})
    elif reg.get('enum'):
        reg['enum'] = {int(a): b for a, b in reg['enum'].items()}
    if isinstance(reg.get('bits'), str):
        reg['bits'] = bitfields.get(reg['bits'], [])
    return reg


def _check_no_read_in_blocks(regs: dict[str, dict[str, Any]], blocks: list[dict[str, Any]]) -> None:
    """Sicherheitsnetz: feste Leseblocke duerfen keine ``no_read``-Register beruehren.

    :param regs: alle normalisierten Register
    :param blocks: feste Blockdefinitionen der Definition (``start``/``count``)
    :raises ValueError: wenn ein Blockbereich ein ``no_read``-Register enthaelt

    """
    for reg in regs.values():
        if not reg.get('no_read'):
            continue
        for block in blocks:
            if block['start'] <= reg['addr'] < block['start'] + block['count']:
                raise ValueError(
                    f'Block {block["start"]}+{block["count"]} würde no_read-Register '
                    f'{reg["name"]} ({reg["addr"]}) lesen'
                )


# ======================================================================
# 3. Dekodieren und Kodieren
# ======================================================================


def is_serial_target(target: str) -> bool:
    """Erkennt serielle Zielangaben (Modbus RTU).

    :param target: Zielangabe (IP/Hostname oder serieller Port)
    :return: True fuer COM-Port, ``/dev/...``-Device oder ``serial:``-Praefix

    """
    return bool(re.match(r'^(COM\d+|/dev/\S+|serial:.+)$', target, re.I))


def _decode_str(words: list[int]) -> str:
    """Registerwoerter als ASCII-String dekodieren (Hoch-/Tiefbyte je Wort).

    :param words: gelesene 16-Bit-Woerter des Registers
    :return: bereinigter String (NUL-Fuellzeichen und Randlaeere entfernt)

    """
    chars = []
    for word in words:
        hi, lo = (word >> 8) & 0xFF, word & 0xFF
        if hi:
            chars.append(chr(hi))
        if lo:
            chars.append(chr(lo))
    return ''.join(chars).rstrip('\x00').strip()


def _decode_time(ym: int, dh: int, ms: int) -> str | None:
    """Drei TIME-Woerter (Jahr/Monat, Tag/Stunde, Minute/Sekunde) formatieren.

    :param ym: Wort Jahr/Monat
    :param dh: Wort Tag/Stunde
    :param ms: Wort Minute/Sekunde
    :return: "YYYY-MM-DD HH:MM:SS" oder None bei ungueltigem Wert

    """
    if ym in (0, 0xFFFF):
        return None
    year, month, day, hour, minute, second = ym >> 8, ym & 0xFF, dh >> 8, dh & 0xFF, ms >> 8, ms & 0xFF
    return f'20{year:02d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}'


def _decode_hhmm(word: int) -> str | None:
    """Ein HHMM-Wort (Stunde im Hochbyte) als Uhrzeit formatieren.

    :param word: HHMM-Wort
    :return: "HH:MM" oder None beim Nullmuster 0xFFFF

    """
    return None if word == 0xFFFF else f'{word >> 8:02d}:{word & 0xFF:02d}'


def decode_register(reg: dict[str, Any], words: list[int], raw: bool = False) -> Any:
    """Rohwörter eines Registers übersetzen.

    :param reg: normalisierte Registerbeschreibung (``type``, ``len``, ``scale`` ...)
    :param words: die gelesenen 16-Bit-Wörter, beginnend bei ``reg["addr"]``
    :param raw: Rohwerte liefern statt der dekodierten/klartextlichen Darstellung
    :return: String, ``None``, Uhrzeit, Zahl, Liste oder Bitfeld-Namen - je nach Typ
    """
    reg_type = reg['type']
    if reg_type == 'STR':
        return _decode_str(words)
    if reg_type == 'TIME':
        return words if raw else _decode_time(*words)
    if reg_type == 'HHMM':
        return words[0] if raw else _decode_hhmm(words[0])
    if reg_type == 'FLOAT':
        value = struct.unpack('>f', struct.pack('>HH', *words))[0]
        return value if raw else (None if value != value else round(value, 3))

    value = _combine_words(reg, words, raw)
    if isinstance(value, list):
        # Feld aus Einzelwörtern (mit Null-Muster-Ersetzung) - bereits fertig
        return value
    return value if raw else _decoded_value(reg, value)


def _combine_words(reg: dict[str, Any], words: list[int], raw: bool) -> int | list[int]:
    """Woerter zu einem Ganzzahlwert zusammenfuegen oder Wortliste liefern.

    :param reg: normalisierte Registerbeschreibung
    :param words: gelesene Woerter, beginnend bei ``reg["addr"]``
    :param raw: bei True wird das Nullmuster nicht zu None umgewandelt
    :return: Integer (U32/S32/U64, S16-Vorzeichen) oder Wortliste bei
    Mehrwort-Registern ohne bekannten Ganzzahltyp

    """
    reg_type = reg['type']
    if reg_type in ('U32', 'S32', 'U64'):
        value = 0
        for word in words:
            value = (value << 16) | word
        if reg_type == 'S32' and value >= 1 << 31:
            value -= 1 << 32
        return value
    if reg['len'] > 1:
        null = reg.get('null')
        return [None if (not raw and null is not None and w == null) else w for w in words]
    value = words[0]
    if reg_type == 'S16' and value >= 0x8000:
        value -= 0x10000
    return value


def _decoded_value(reg: dict[str, Any], value: int) -> Any:
    """Ganzzahlwert gemaess Registerbeschreibung in die Anzeigedarstellung ueberfuehren.

    :param reg: normalisierte Registerbeschreibung
    :param value: vorzeichenbehafteter Ganzzahlwert aus :func:`_combine_words`
    :return: None (Nullmuster), Split-Dict, Bitnamen-Liste, Enum-Label,
    skalierter Wert oder Ursprungswert

    """
    null = reg.get('null')
    if null is not None and value == null and not (reg.get('enum') and value in reg['enum']):
        return None
    if reg.get('split'):
        return {reg['split'][0]: value >> 8, reg['split'][1]: value & 0xFF}
    if 'bits' in reg:
        return _decode_bits(reg['bits'], value)
    if reg.get('enum'):
        return reg['enum'].get(value, value)
    if reg['scale'] != 1:
        return value / reg['scale']
    return value


def _decode_bits(names: list[str], value: int) -> list[str]:
    """Namen der gesetzten Bits eines Bitfelds liefern.

    :param names: Bitnamen (Index 0 = niederwertigstes Bit, "" = unbenannt)
    :param value: zu pruefender Rohwert
    :return: Liste der Namen gesetzter Bits (unbenannte als "bitN")

    """
    bit_len = max(16, len(names))
    return [(names[i] if i < len(names) and names[i] else f'bit{i}') for i in range(bit_len) if (value >> i) & 1]


def encode_value(reg: dict[str, Any], text: Any) -> int:
    """Einen Schreibwert (Text/Zahl) in den zu schreibenden Rohwert umwandeln.

    Erlaubt sind je nach Register: eine Uhrzeit "HH:MM", ein Enum-Klartext
    oder -zahl, sowie eine Zahl (mit ``scale`` skaliert) innerhalb des
    ``range``.

    :param reg: normalisierte Registerbeschreibung
    :param text: Schreibwert als Zahl, Enum-Label, Enum-Rohwert oder "HH:MM"
    :return: Rohwert fuer den Modbus-Schreibvorgang (ohne Skalierung)
    :raises ValueError: bei ungueltigem Wert, unpassendem Format oder
    nicht unterstuetztem Typ

    """
    text = str(text).strip()
    if reg['type'] == 'HHMM':
        return _encode_hhmm(text)
    if reg.get('enum'):
        return _encode_enum(reg, text)
    return _encode_number(reg, text)


def _encode_hhmm(text: str) -> int:
    """Uhrzeit "HH:MM" in ein HHMM-Wort (Stunde im Hochbyte) wandeln.

    :param text: Uhrzeit als "HH:MM"
    :return: HHMM-Wort
    :raises ValueError: bei falschem Format oder Bereich

    """
    try:
        hour, minute = (int(x) for x in text.split(':'))
    except ValueError:
        raise ValueError('Zeit im Format HH:MM erwartet') from None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError('Zeit außerhalb 00:00-23:59')
    return (hour << 8) | minute


def _encode_enum(reg: dict[str, Any], text: str) -> int:
    """Enum-Klartext (Groß-/Kleinschreibung egal) oder Enum-Zahl in den Rohwert wandeln.

    :param reg: normalisierte Registerbeschreibung mit ``enum``
    :param text: Enum-Label oder -Rohwert
    :return: numerischer Enum-Wert
    :raises ValueError: wenn der Wert weder Label noch gueltiger Rohwert ist

    """
    enum: dict[int, str] = reg['enum']
    for key, label in enum.items():
        if text.lower() == str(label).lower():
            return key
    try:
        as_int = int(text)
    except ValueError:
        as_int = None
    if as_int in enum:
        return as_int
    raise ValueError('Erlaubte Werte: ' + ', '.join(f'{v} ({k})' for k, v in enum.items()))


def _encode_number(reg: dict[str, Any], text: str) -> int:
    """Dezimalwert mit ``scale`` in den Rohwert uebersetzen und gegen ``range`` pruefen.

    :param reg: normalisierte Registerbeschreibung (U16/S16, 1 Wort)
    :param text: Wert in Anzeigedarstellung (z. B. "11" fuer 11 kW)
    :return: ganzzahliger Rohwert
    :raises ValueError: bei nicht schreibbarem Typ, Nicht-Zahl oder
    Bereichsueberschreitung

    """
    if reg['type'] not in ('U16', 'S16') or reg['len'] != 1:
        raise ValueError(f'Typ {reg["type"]} (len {reg["len"]}) wird für das Schreiben nicht unterstützt')
    try:
        raw = int(round(float(text) * reg['scale']))
    except ValueError:
        raise ValueError('Zahl erwartet') from None
    low, high = reg.get('range', [-0x8000, 0x7FFF] if reg['type'] == 'S16' else [0, 0xFFFF])
    if not low <= raw <= high:
        scale = reg['scale']
        raise ValueError(f'Wert außerhalb {low / scale:g}..{high / scale:g} {reg.get("unit") or ""}'.rstrip())
    return raw


# ======================================================================
# 4. Modbus-Transport (niedrige Ebene)
# ======================================================================


class ModbusTransport:
    """Niedrige Modbus-Schicht: Verbindung, robuste Rohzugriffe, Fehler-Gedächtnis.

    Der Transport kennt die Registerdefinition nicht; er liest und schreibt
    reine Wortbereiche. Abgelehnte Adressen merkt er sich in
    :attr:`bad_addresses`, damit sie bei späteren Planungen übersprungen werden.
    """

    def __init__(
        self,
        target: str,
        port: int = DEFAULT_PORT,
        device_id: int = DEFAULT_UNIT,
        baud: int = DEFAULT_BAUD,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """Transport fuer ein GoodWe-Gerat anlegen (noch ohne Verbindung).

        :param target: IP/Hostname (TCP) oder serieller Port (COM3, /dev/...,
        serial:...)
        :param port: TCP-Port
        :param device_id: Modbus-Unit-/Device-ID
        :param baud: Baudrate fuer serielle Verbindungen
        :param timeout: Timeout in Sekunden pro Modbus-Aufruf

        """
        self._target = target
        self._port = port
        self._device_id = device_id
        self._baud = baud
        self._timeout = timeout
        self._client: Any = None
        self._lock = threading.Lock()
        #: vom Gerät abgelehnte Startadressen (werden nicht erneut gelesen)
        self.bad_addresses: set[int] = set()
        self._rejected: set[int] = set()

    # ------------------------------------------------------------------
    # Verbindung
    # ------------------------------------------------------------------

    def open(self) -> bool:
        """Verbindung aufbauen (idempotent).

        :return: True bei bestehender Verbindung, sonst False

        """
        if self._client is not None:
            return True
        with self._lock:
            try:
                client = self._create_client()
                if not client.connect():
                    raise OSError('connect() fehlgeschlagen')
            except Exception as exc:
                _LOGGER.warning('Verbindung zu %s fehlgeschlagen: %s', self._target, exc)
                return False
            self._client = client
            return True

    def close(self) -> None:
        """Verbindung schliessen (idempotent).

        :return: None

        """
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                finally:
                    self._client = None

    def _create_client(self):
        """pymodbus-Client passend zum Ziel anlegen (TCP oder seriell).

        :return: noch nicht verbundener pymodbus-Client

        """
        if is_serial_target(self._target):
            from pymodbus.client import ModbusSerialClient

            device = re.sub(r'^serial:', '', self._target, flags=re.I)
            return ModbusSerialClient(
                port=device, baudrate=self._baud, bytesize=8, parity='N', stopbits=1, timeout=self._timeout
            )
        from pymodbus.client import ModbusTcpClient

        return ModbusTcpClient(self._target, port=self._port, timeout=self._timeout, retries=1)

    # ------------------------------------------------------------------
    # Rohzugriffe
    # ------------------------------------------------------------------

    def _call(self, func: Callable, *args: Any, **kwargs: Any):
        """pymodbus-Aufruf mit Unit-ID ausfuehren.

        :param func: pymodbus-Methode (read_holding_registers, write_register, ...)
        :param args: Positionsargumente der Methode
        :param kwargs: Schluesselwortargumente der Methode
        :return: Antwortobjekt des Geraets

        """
        try:
            return func(*args, **kwargs, device_id=self._device_id)
        except TypeError:
            return func(*args, **kwargs, slave=self._device_id)

    def read_block(self, address: int, count: int, quiet: bool = False) -> tuple[str, list[int] | None]:
        """Ein zusammenhaengendes Wortstueck lesen.

        :param address: Startadresse
        :param count: Anzahl Woerter
        :param quiet: keine Warn-/Debug-Ausgabe bei Ablehnung oder Fehler
        :return: ``("ok", Woerterliste)`` | ``("addr", None)`` wenn das Geraet
        die Adresse nicht kennt | ``("rejected", None)`` bei einem anderen
        Fehlercode (z. B. busy) | ``("io", None)`` bei Verbindungs-/Laufzeitfehler

        """
        if not self.open():
            return 'io', None
        with self._lock:
            try:
                result = self._call(self._client.read_holding_registers, address, count=count)
            except Exception as exc:
                if not quiet:
                    _LOGGER.warning('Lese-Exception bei %d: %s', address, exc)
                return 'io', None
            if result.isError():
                if hasattr(result, 'exception_code'):
                    if not quiet:
                        _LOGGER.debug(
                            'Adresse %d count=%d abgelehnt (Exception %s)', address, count, result.exception_code
                        )
                    return ('addr' if result.exception_code == ILLEGAL_DATA_ADDRESS else 'rejected'), None
                if not quiet:
                    _LOGGER.warning('Keine Antwort bei %d count=%d: %s', address, count, result)
                return 'io', None
            return 'ok', list(result.registers)

    def read_into(self, start: int, count: int, words: dict[int, int]) -> bool:
        """Block lesen und in ``words`` ablegen; abgelehnte Blocke werden halbiert.

        Einzeladressen, die das Geraet nicht kennt, landen in
        :attr:`bad_addresses`. Bei anderen Ablehnungen wird die Adresse beim
        naechsten Lesen erneut versucht.

        :param start: Startadresse des Blocks
        :param count: Blocklaenge in Woertern
        :param words: Ziel-Dictionary Adresse -> Wort (wird ergaenzt)
        :return: True wenn abgeschlossen (auch nach teilweiser Halbierung),
        False nur bei Verbindungsfehler

        """
        kind, result = self.read_block(start, count)
        if kind == 'ok':
            words.update({start + i: w for i, w in enumerate(result)})
            return True
        if kind == 'io':
            return False
        if count == 1:
            if kind == 'addr':
                self.bad_addresses.add(start)
            elif start not in self._rejected:
                self._rejected.add(start)
                _LOGGER.warning('Adresse %d wird abgelehnt, neuer Versuch beim naechsten Lesen', start)
            return True
        half = count // 2
        return self.read_into(start, half, words) and self.read_into(start + half, count - half, words)

    def write_register(self, address: int, value: int) -> bool:
        """Ein einzelnes Register schreiben.

        :param address: Zieladresse
        :param value: zu schreibender Rohwert
        :return: True bei Erfolg, sonst False

        """
        with self._lock:
            if not self.open():
                return False
            try:
                result = self._call(self._client.write_register, address, value)
            except Exception as exc:
                _LOGGER.warning('Schreib-Exception Reg %d: %s', address, exc)
                return False
            if result.isError():
                _LOGGER.warning('Schreibfehler Reg %d Wert %d: %s', address, value, result)
                return False
            return True


# ======================================================================
# 5. Geräte-Client (hohe Ebene)
# ======================================================================


def plan_blocks(addresses: list[int], avoid: set[int] | frozenset[int] = frozenset()) -> list[tuple[int, int]]:
    """Sortierte Einzeladressen zu wenigen Leseblocken zusammenfassen.

    Benachbarte Adressen werden zusammengelesen, solange die Luecke
    <= ``MAX_GAP`` und die Blocklaenge <= ``MAX_SPAN`` bleibt und die Luecke
    keine Adresse aus ``avoid`` enthaelt.

    :param addresses: aufsteigend sortierte, eindeutige Wortadressen
    :param avoid: Adressen, die nicht mitgelesen werden duerfen
    :return: Liste ``(start, count)`` der Leseblocke

    """
    blocks: list[tuple[int, int]] = []
    start = previous = None
    for address in addresses:
        if start is None:
            start = previous = address
        elif (
            address - previous - 1 <= MAX_GAP
            and address - start + 1 <= MAX_SPAN
            and avoid.isdisjoint(range(previous + 1, address))
        ):
            previous = address
        else:
            blocks.append((start, previous - start + 1))
            start = previous = address
    if start is not None:
        blocks.append((start, previous - start + 1))
    return blocks


class GoodWeModbusClient:
    """Modbus-Client für GoodWe-Geräte auf Basis einer Registerdefinition.

    Register werden über ihre Namen aus der Definition adressiert. Adressen
    bündelt der Client in wenige Block-Lesevorgänge und dekodiert die Werte
    gemäß Typ, Skalierung, Enum und Bitfeld. Die letzten Ergebnisse stehen in
    ``data`` (dekodiert) und ``data_raw`` (Rohwerte).

    ``read_all()`` und ``read_names()`` liefern dekodierten Wert und Rohwert
    aus ein- und demselben Lesevorgang (empfohlene API, nutzt das Plugin).
    ``read_registers_by_names()`` und ``read_all_blocks()`` geben dagegen nur
    eine der beiden Wertewelten zurück (genutzt vom CLI).
    """

    def __init__(
        self,
        target: str,
        port: int = DEFAULT_PORT,
        device_id: int = DEFAULT_UNIT,
        baud: int = DEFAULT_BAUD,
        definition: dict[str, Any] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """Client fuer ein GoodWe-Gerat mit gegebener Registerdefinition anlegen.

        :param target: IP/Hostname (TCP) oder serieller Port
        :param port: TCP-Port
        :param device_id: Modbus-Unit-/Device-ID
        :param baud: Baudrate fuer serielle Verbindungen
        :param definition: rohe Registerdefinition (Dict, siehe
        :func:`load_definition`); wird normalisiert
        :param timeout: Sekunden pro Modbus-Aufruf

        """
        self._transport = ModbusTransport(target, port=port, device_id=device_id, baud=baud, timeout=timeout)

        normalized = normalize(definition or {})
        self.regs: dict[str, dict[str, Any]] = normalized.get('registers', {})
        self.blocks: list[dict[str, Any]] = normalized.get('blocks', [])
        self.groups: dict[str, str] = normalized.get('groups', {})
        self.default_groups: list[str] = normalized.get('default_groups', [])
        self.summary_keys: list[str] = normalized.get('summary', [])

        #: dekodierter letzter Wert je Registernname
        self.data: dict[str, Any] = {}
        #: Rohwert (raw=True) je Registernname
        self.data_raw: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # Verbindung (Delegation an den Transport)
    # ------------------------------------------------------------------

    def open(self) -> bool:
        """Verbindung zum Geraet oeffnen (idempotent).

        :return: True bei bestehender Verbindung

        """
        return self._transport.open()

    def close(self) -> None:
        """Verbindung zum Geraet schliessen.

        :return: None

        """
        self._transport.close()

    # ------------------------------------------------------------------
    # Lesen: bevorzugte API (ein Durchlauf -> decoded und raw)
    # ------------------------------------------------------------------

    def read_all(self) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Alle lesbaren Register in Blocken lesen.

        Bei festen ``blocks:`` (Wallbox) werden diese verwendet, sonst werden
        alle Adressen der lesbaren Register dynamisch zu Blocken geplant.
        Fuellt ``data``/``data_raw``.

        :return: ``(decoded, raw)`` beider Wertewelten; None bei
        Verbindungsfehler bzw. fehlgeschlagenem ``required``-Block

        """
        if self.blocks:
            words = self._read_fixed_blocks()
        else:
            readable = [n for n, r in self.regs.items() if not r.get('no_read')]
            words = self._read_words(self._addresses_of(readable))
        if words is None:
            return None

        decoded, rawv = self._decode(words, self.regs.keys())
        self.data.update(decoded)
        self.data_raw.update(rawv)
        return decoded, rawv

    def read_names(self, names: list[str]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Die genannten Register in Blocken lesen - decoded und raw in einem Durchlauf.

        :param names: Registernamen; werden zu minimalen Blocken geplant
        :return: ``(decoded, raw)`` oder None bei Verbindungsfehler
        :raises ValueError: bei unbekanntem oder nicht lesbarem
        (``no_read``) Register

        """
        self._check_readable(names)
        words = self._read_words(self._addresses_of(names))
        if words is None:
            return None

        decoded, rawv = self._decode(words, set(names))
        self.data.update(decoded)
        self.data_raw.update(rawv)
        return decoded, rawv

    # ------------------------------------------------------------------
    # Lesen: Einzel-Welt-API (CLI)
    # ------------------------------------------------------------------

    def read_registers_by_names(self, names: list[str], raw: bool = False) -> dict[str, Any] | None:
        """Benannte Register lesen und nur die gewuenschte Wertewelt zurueckgeben.

        :param names: Registernamen (siehe :meth:`read_names`)
        :param raw: Rohwerte statt der dekodierten Werte
        :return: Dictionary Name -> Wert; None bei Verbindungsfehler
        :raises ValueError: bei unbekanntem oder nicht lesbarem Register

        """
        result = self.read_names(names)
        if result is None:
            return None
        decoded, rawv = result
        return rawv if raw else decoded

    def read_register_by_number(self, number: int, raw: bool = False) -> Any:
        """Das Register mit der angegebenen Nummer (Modbus-Adresse) lesen.

        Die Nummer wird auf ein bekanntes Register abgebildet (exakte
        Startadresse, andernfalls ein Register, das diese Adresse umfasst) und
        wie :meth:`read_names` gelesen; ``data``/``data_raw`` werden dabei
        aufgefuellt.

        :param number: Registeradresse (dezimal), z. B. ``35001``
        :param raw: Rohwert statt des dekodierten Wertes
        :return: Wert des Registers; None bei Verbindungsfehler
        :raises ValueError: wenn an der Adresse kein Register definiert ist
        oder es nicht gelesen werden darf (``no_read``)

        """
        name = self._name_for_address(number)
        if name is None:
            raise ValueError(f'Kein Register an Adresse {number} definiert')
        result = self.read_names([name])
        if result is None:
            return None
        decoded, rawv = result
        return (rawv if raw else decoded).get(name)

    def read_all_blocks(self, raw: bool = False, groups: set[str] | list[str] | None = None) -> dict[str, Any] | None:
        """Alle Register einer Gruppenauswahl (Standard: ``default_groups``) lesen.

        Feste ``blocks:`` werden als Ganzes gelesen; sonst werden die Adressen
        der getroffenen Register dynamisch geplant. Fuellt ``data``.

        :param raw: Rohwerte statt der dekodierten Werte
        :param groups: auf diese Gruppen beschraenken (None = Standardauswahl)
        :return: Dictionary Name -> Wert; None bei Verbindungsfehler

        """
        if self.blocks:
            words = self._read_fixed_blocks()
        else:
            words = self._read_words(self._addresses_of(self._group_names(groups)))
        if words is None:
            return None

        keep = self._group_names(groups) if groups is not None else self.regs.keys()
        decoded, rawv = self._decode(words, keep)
        out = rawv if raw else decoded
        self.data.update(out)
        return out

    def read_range(self, start: int, end: int) -> dict[int, int] | None:
        """Rohwoerter eines Adressbereichs lesen (fuer den CLI-Befehl ``dump``).

        :param start: erste Adresse (dezimal)
        :param end: letzte Adresse (inklusive)
        :return: Dictionary Adresse -> Wort; bereits abgelehnte Adressen
        fehlen; None bei Verbindungsfehler

        """
        skip = self._unreadable_addresses()
        need = [a for a in range(start, end + 1) if a not in skip]
        return self._read_words(need)

    # ------------------------------------------------------------------
    # Lese-Interna
    # ------------------------------------------------------------------

    def _check_readable(self, names: list[str]) -> None:
        """Namen auf Existenz pruefen; ``no_read``-Register sind zum Lesen gesperrt.

        :param names: gewuenschte Registernamen
        :raises ValueError: bei unbekanntem oder nicht lesbarem (``no_read``)
        Register

        """
        for name in names:
            if name not in self.regs:
                raise ValueError(f'Unbekanntes Register: {name}')
            if self.regs[name].get('no_read'):
                raise ValueError(f'{name} ({self.regs[name]["addr"]}) darf nicht gelesen werden')

    def _name_for_address(self, address: int) -> str | None:
        """Registernamen zu einer Wortadresse finden.

        :param address: Registeradresse (dezimal)
        :return: Name des Registers, das an ``address`` beginnt; andernfalls
        Name eines Registers, dessen Bereich ``address`` umfasst; sonst None

        """
        for name, reg in self.regs.items():
            if reg['addr'] == address:
                return name
        for name, reg in self.regs.items():
            if reg['addr'] <= address < reg['addr'] + reg['len']:
                return name
        return None

    def _unreadable_addresses(self) -> set[int]:
        """Adressen, die nie gelesen werden duerfen, auch nicht beim Ueberbruecken einer Luecke.

        Das sind die vom Geraet abgelehnten Adressen und die der ``no_read``-Register.
        """
        no_read = {a for r in self.regs.values() if r.get('no_read') for a in range(r['addr'], r['addr'] + r['len'])}
        return no_read | self._transport.bad_addresses

    def _addresses_of(self, names) -> list[int]:
        """Alle Wortadressen der genannten Register sammeln.

        :param names: beliebige Folge bekannter Registernamen
        :return: sortierte Liste der Adressen ohne bekannte Fehladressen

        """
        skip = self._unreadable_addresses()
        addresses = set()
        for name in names:
            reg = self.regs[name]
            addresses.update(range(reg['addr'], reg['addr'] + reg['len']))
        return sorted(addresses - skip)

    def _read_words(self, addresses: list[int]) -> dict[int, int] | None:
        """Adressen als geplante Blocke lesen.

        :param addresses: zu lesende Wortadressen
        :return: Dictionary Adresse -> Wort; None bei Verbindungsfehler
        (Verbindung wird dann geschlossen)

        """
        words: dict[int, int] = {}
        for start, count in plan_blocks(addresses, self._unreadable_addresses()):
            if not self._transport.read_into(start, count, words):
                self.close()
                return None
        return words

    def _read_fixed_blocks(self) -> dict[int, int] | None:
        """Feste ``blocks:`` der Definition lesen (Wallbox-Stil, no_read-sicher).

        Optionale fehlgeschlagene Blocke werden uebersprungen.

        :return: Dictionary Adresse -> Wort; None, wenn ein
        ``required``-Block fehlgeschlagen ist

        """
        words: dict[int, int] = {}
        for block in self.blocks:
            _kind, result = self._transport.read_block(block['start'], block['count'], quiet=block.get('quiet', False))
            if result is None:
                if block.get('required'):
                    return None
                continue
            words.update({block['start'] + i: w for i, w in enumerate(result)})
        return words

    def _group_names(self, groups: set[str] | list[str] | None) -> list[str]:
        """Namen der Register einer Gruppenauswahl.

        :param groups: gewuenschte Gruppen; None verwendet ``default_groups``,
        eine leere Auswahl bedeutet alle Register
        :return: Liste der getroffenen Registernamen

        """
        target = set(groups) if groups is not None else set(self.default_groups)
        return [name for name, reg in self.regs.items() if not target or reg.get('group') in target]

    def _decode(self, words: dict[int, int], keep) -> tuple[dict[str, Any], dict[str, Any]]:
        """Rohwoerter in dekodierten Wert und Rohwert je Registernamen uebersetzen.

        :param words: Dictionary Adresse -> Wort aus dem Lesevorgang
        :param keep: nur diese Registernamen auswerten
        :return: Tuple ``(decoded, raw)``; Register deren Woerter fehlen,
        fehlen in beiden Dicts

        """
        decoded: dict[str, Any] = {}
        rawv: dict[str, Any] = {}
        for name, reg in self.regs.items():
            if name not in keep:
                continue
            span = range(reg['addr'], reg['addr'] + reg['len'])
            if all(address in words for address in span):
                reg_words = [words[address] for address in span]
                decoded[name] = decode_register(reg, reg_words, raw=False)
                rawv[name] = decode_register(reg, reg_words, raw=True)

        # Speziallogik Wallbox: charge_duration ist nur beim Laden (Status 3) gültig
        if 'charge_duration' in decoded and 'status' in self.regs:
            if words.get(self.regs['status']['addr']) != 3:
                decoded['charge_duration'] = 0
        return decoded, rawv

    # ------------------------------------------------------------------
    # Schreiben
    # ------------------------------------------------------------------

    def write(self, name: str, value: Any) -> bool:
        """Ein schreibbares Register schreiben.

        Der Wert wird gegen die Definition validiert (Enum, Bereich,
        Zugriff, Modellgrenze ``limit``).

        :param name: Registernamen
        :param value: Schreibwert (Zahl, Enum-Label oder "HH:MM"; siehe
        :func:`encode_value`)
        :return: True bei Erfolg, False bei Bus-/Protokollfehler
        :raises ValueError: wenn das Register unbekannt, nicht schreibbar
        oder der Wert ungueltig ist

        """
        reg = self.regs.get(name)
        if reg is None:
            raise ValueError(f'Unbekanntes Register: {name}')
        if reg['access'] != 'RW' or reg.get('protected'):
            raise ValueError(f'{name} ist nicht schreibbar')
        if reg['len'] != 1:
            raise ValueError(f'{name}: Schreiben von {reg["len"]} Registern wird nicht unterstützt')

        raw = encode_value(reg, value)
        if reg.get('limit') == 'model_power':
            max_kw = self._max_power_kw()
            if raw > int(round(max_kw * reg['scale'])):
                raise ValueError(f'Maximum für dieses Modell: {max_kw:g} kW')

        # Modbus uebertraegt vorzeichenlose Woerter: negative S16-Werte im Zweierkomplement
        return self._transport.write_register(reg['addr'], raw & 0xFFFF)

    def _max_power_kw(self) -> float:
        """Leistungsobergrenze der Wallbox nach Typ ermitteln (7 / 11 / 22 kW).

        :return: Grenzwert in kW (22.0 wenn nicht bestimmbar)

        """
        if 'power_spec' not in self.regs or 'pile_type' not in self.regs:
            return 22.0
        readings = self.read_registers_by_names(['power_spec', 'pile_type'], raw=True)
        if not readings:
            return 22.0
        if readings.get('pile_type') == 1:
            return 7.0
        return {0: 7.0, 1: 11.0, 2: 22.0}.get(readings.get('power_spec'), 22.0)

    @staticmethod
    def detect_device_id(target: str, port: int = DEFAULT_PORT, baud: int = DEFAULT_BAUD) -> int | None:
        """Unit-ID finden, indem Kandidaten an typischen Adressen getestet werden.

        :param target: IP/Hostname oder serieller Port
        :param port: TCP-Port (nur fuer TCP-Ziele)
        :param baud: Baudrate (nur fuer serielle Ziele)
        :return: die erste antwortende Unit-ID oder None

        """
        for device_id in SCAN_DEVICE_IDS:
            probe = GoodWeModbusClient(target, port=port, device_id=device_id, baud=baud)
            try:
                if not probe.open():
                    continue
                for address in SCAN_PROBE_ADDRESSES:
                    kind, _words = probe._transport.read_block(address, 1, quiet=True)
                    if kind == 'ok':
                        return device_id
            except Exception:
                pass
            finally:
                probe.close()
        return None
