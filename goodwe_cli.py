#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI-Werkzeug für GoodWe-Geräte (Inverter & Wallbox) auf Basis von ``goodwe_client``.

Voraussetzung: ``pip install pymodbus pyyaml`` (für serielle Geräte zusätzlich ``pyserial``)

Beispiele::

    python goodwe_cli.py 192.168.1.19 --device-id 247 --registers registers_charger.yaml status
    python goodwe_cli.py 192.168.1.19 --device-id 247 --registers registers_charger.yaml set charge_mode pv
    python goodwe_cli.py 192.168.2.18 --unit 247 --registers registers_inverter.yaml summary
    python goodwe_cli.py 192.168.2.18 --unit 247 --registers registers_inverter.yaml status --group battery bms
    python goodwe_cli.py - --registers registers_inverter.yaml groups
    python goodwe_cli.py - --registers registers_charger.yaml registers

Ablauf: Definition laden/normalisieren -> Parser bauen (mit schreibbaren
Register-Namen als choices) -> Offline-Befehle direkt, sonst Client erzeugen
und Unterbefehl ausführen.

Aufbau des Moduls
-----------------
1. Ausgabe-Helfer   – Textdarstellung von Status/Summary/Tabellen/Dumps
2. Befehle          – ein ``cmd_*`` pro Unterbefehl
3. Parser/Hauptteil – ``build_parser`` und ``main``
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from typing import Any

try:
    # Direktstart aus dem Plugin-Ordner: python goodwe_cli.py ...
    from goodwe_client import (
        DEFAULT_BAUD,
        DEFAULT_PORT,
        DEFAULT_UNIT,
        GROUP_ORDER,
        MAX_DUMP_SPAN,
        GoodWeModbusClient,
        load_definition,
        normalize,
    )
except ImportError:  # Aufruf als Teil des Plugin-Pakets (python -m ...)
    from .goodwe_client import (
        DEFAULT_BAUD,
        DEFAULT_PORT,
        DEFAULT_UNIT,
        GROUP_ORDER,
        MAX_DUMP_SPAN,
        GoodWeModbusClient,
        load_definition,
        normalize,
    )

# ======================================================================
# 1. Ausgabe-Helfer
# ======================================================================

def _fmt(value: Any) -> str:
    """Anzeigewert fuer dict/list/float/String einheitlich formatieren.

    :param value: beliebiger dekodierter Wert
    :return: darstellbarer Text

    """
    if isinstance(value, dict):
        return ", ".join(f"{k}={v}" for k, v in value.items())
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _fmt_value_with_unit(reg: dict[str, Any], value: Any) -> str:
    """Wert mit Einheit formatieren (Einheit nur bei Nicht-Textwerten).

    :param reg: Registerbeschreibung (liefert ``unit``)
    :param value: anzuzeigender Wert
    :return: formatierter Text ggf. inkl. Einheit

    """
    unit = f" {reg['unit']}" if reg.get("unit") and not isinstance(value, str) else ""
    return f"{_fmt(value)}{unit}"


def ordered_groups(regs: dict[str, dict[str, Any]]) -> list[str]:
    """Gruppen in Anzeigereihenfolge sortieren.

    :param regs: normalisierte Register der Definition
    :return: erst die vorhandenen Gruppen in ``GROUP_ORDER``-Reihenfolge,
    dann unbekannte sortiert

    """
    present = {r.get("group") for r in regs.values() if r.get("group")}
    return [g for g in GROUP_ORDER if g in present] + sorted(present - set(GROUP_ORDER))


def print_status(data: dict[str, Any], regs: dict[str, dict[str, Any]]) -> None:
    """Registerwerte gruppiert nach ``group`` auf stdout ausgeben.

    :param data: auszugebende Werte (Name -> Wert)
    :param regs: normalisierte Registerbeschreibung
    :return: None (direkte Konsolenausgabe)

    """
    for group in ordered_groups(regs):
        lines = []
        for name, value in data.items():
            reg = regs.get(name, {})
            if reg.get("group") != group or value in (None, "", []):
                continue
            lines.append(f"  {name:<34} {_fmt_value_with_unit(reg, value)}")
        if lines:
            print(f"[{group}]")
            print("\n".join(lines))
    if data.get("transparent_mode") == "on":
        print("ACHTUNG: Transparent-Modus aktiv (keine IOT-Cloud-Kommunikation)")


def print_summary(data: dict[str, Any], regs: dict[str, dict[str, Any]], order: list[str]) -> None:
    """Nur die Summary-Register in definierter Reihenfolge ausgeben.

    :param data: gelesene Werte (Name -> Wert)
    :param regs: normalisierte Registerbeschreibung
    :param order: Reihenfolge der Summary-Register
    :return: None (direkte Konsolenausgabe)

    """
    for name in order:
        if name in data and data[name] not in (None, ""):
            print(f"  {name:<36} {_fmt_value_with_unit(regs.get(name, {}), data[name])}")


def print_register_table(regs: dict[str, dict[str, Any]]) -> None:
    """Sortierte Tabelle aller Register einer Definition ausgeben.

    :param regs: normalisierte Registerbeschreibung
    :return: None (direkte Konsolenausgabe)

    """
    print(f"{'addr':>6} {'len':>3} {'type':<5} {'acc':<3} {'scale':>5} {'unit':<5} {'group':<11} name / details")
    for reg in sorted(regs.values(), key=lambda r: r["addr"]):
        if reg.get("enum"):
            extra = "  {" + ", ".join(f"{k}={v}" for k, v in reg["enum"].items()) + "}"
        elif reg.get("bits"):
            extra = f"  bits({len(reg['bits'])})"
        elif "range" in reg:
            extra = f"  raw {reg['range'][0]}..{reg['range'][1]}"
        else:
            extra = ""
        flags = "".join([
            " [NO_READ]" if reg.get("no_read") else "",
            " [PROTECTED]" if reg.get("protected") else "",
        ])
        print(f"{reg['addr']:>6} {reg['len']:>3} {reg['type']:<5} {reg['access']:<3} {reg['scale']:>5} "
              f"{reg.get('unit') or '':<5} {reg.get('group') or '':<11} {reg['name']}{extra}{flags}")


def print_groups(norm: dict[str, Any], regs: dict[str, dict[str, Any]]) -> None:
    """Verfuegbare Gruppen mit Registeranzahl (und Beschreibung) ausgeben.

    :param norm: normalisierte Gesamtdefinition (fuer ``groups``/
    ``default_groups``)
    :param regs: normalisierte Registerbeschreibung
    :return: None (direkte Konsolenausgabe)

    """
    groups_dict = norm.get("groups", {})
    default_groups = norm.get("default_groups", [])
    if not groups_dict:
        for group in sorted({r.get("group") for r in regs.values() if r.get("group")}):
            count = sum(1 for r in regs.values() if r.get("group") == group)
            print(f"  {group:<15} {count:>4} Register")
        return
    counts = {g: sum(1 for r in regs.values() if r.get("group") == g) for g in groups_dict}
    for group, desc in groups_dict.items():
        mark = "*" if group in default_groups else " "
        print(f"{mark} {group:<15} {counts[group]:>4} Register  {desc}")
    print("\n* = in `status` standardmäßig enthalten (mit --all alle)")


def run_dump(client: GoodWeModbusClient, regs: dict[str, dict[str, Any]],
             start: int, end: int, watch: float | None) -> int:
    """Adressbereich roh dumpen; mit ``watch`` Aenderungen live verfolgen.

    :param client: geoeffneter Client
    :param regs: normalisierte Registerbeschreibung (fuer Namenszuordnung)
    :param start: erste Adresse (dezimal)
    :param end: letzte Adresse (inklusive)
    :param watch: Sekunden fuer Live-Wiederholung; None = einmalig
    :return: Prozess-Exit-Code (0 ok, 1 Lesefehler, 2 ungueltiger Bereich)

    """
    if end < start or end - start > MAX_DUMP_SPAN:
        print(f"Bereich ungültig oder größer als {MAX_DUMP_SPAN} Register.", file=sys.stderr)
        return 2

    owner: dict[int, str] = {}
    for name, reg in regs.items():
        for offset in range(reg["len"]):
            owner[reg["addr"] + offset] = name if reg["len"] == 1 else f"{name}[{offset}]"

    previous: dict[int, int] | None = None
    while True:
        words = client.read_range(start, end)
        if words is None:
            print("Lesen fehlgeschlagen.", file=sys.stderr)
            if not watch:
                return 1
        elif previous is None:
            _print_dump_table(words, owner, start, end)
            previous = words
        else:
            _print_dump_diff(words, previous, owner)
            previous = words
        if not watch:
            return 0
        if not _sleep_or_stop(watch):
            return 0


def _print_dump_table(words: dict[int, int], owner: dict[int, str], start: int, end: int) -> None:
    """Erste Dump-Ausgabe: alle Adressen mit Dezimal/Hex/S16-Darstellung.

    :param words: gelesene Woerter (Adresse -> Wort)
    :param owner: Adresse -> Registernamenszuordnung
    :param start: erste Adresse des Bereichs
    :param end: letzte Adresse des Bereichs
    :return: None (direkte Konsolenausgabe)

    """
    print(f"{'addr':>6} {'dec':>6} {'hex':>6} {'s16':>6}  bekannt als")
    for address in range(start, end + 1):
        if address in words:
            word = words[address]
            signed = word - 0x10000 if word >= 0x8000 else word
            print(f"{address:>6} {word:>6} 0x{word:04X} {signed:>6}  {owner.get(address, '')}")
    rejected = (end - start + 1) - len(words)
    if rejected:
        print(f"({rejected} Adressen vom Gerät abgelehnt und nicht angezeigt)")


def _print_dump_diff(words: dict[int, int], previous: dict[int, int], owner: dict[int, str]) -> None:
    """Dump-Fortsetzung: nur geaenderte Adressen mit Zeitstempel zeigen.

    :param words: aktuelle Woerter (Adresse -> Wort)
    :param previous: Woerter des Vorlaufs
    :param owner: Adresse -> Registernamenszuordnung
    :return: None (direkte Konsolenausgabe)

    """
    timestamp = time.strftime("%H:%M:%S")
    for address in sorted(words):
        if previous.get(address) != words[address]:
            print(f"{timestamp} {address:>6}: {previous.get(address)} -> {words[address]}  {owner.get(address, '')}")


def _sleep_or_stop(seconds: float) -> bool:
    """Schlafen; Abbruch mit Strg+C signalisieren.

    :param seconds: Schlafdauer in Sekunden
    :return: True nach normalem Ende, False bei Abbruch (Strg+C)

    """
    try:
        time.sleep(seconds)
        return True
    except KeyboardInterrupt:
        return False


def _repeat_until_done(read_once, print_once, watch: float | None) -> int:
    """Lese-/Ausgabe-Zyklus einmalig oder wiederholt (``watch``) ausfuehren.

    :param read_once: argumentlose Funktion, die ein Leseergebnis liefert
    :param print_once: nimmt das Leseergebnis an, gibt Exit-Code oder
    None zurueck (None = Zyklus erfolgreich, ggf. fortsetzen)
    :param watch: Sekunden fuer Wiederholung; None/0 = einmalig
    :return: Prozess-Exit-Code (0 ok, 1 Fehler ohne Watch, 0 bei Strg+C)

    """
    while True:
        result = print_once(read_once())
        if result is not None:
            return result
        if not watch:
            return 0
        print("-" * 60)
        if not _sleep_or_stop(watch):
            return 0


# ======================================================================
# 2. Befehle
# ======================================================================

def cmd_registers(regs: dict[str, dict[str, Any]]) -> int:
    """Offline-Befehl: Register-Tabelle der Definition anzeigen.

    :param regs: normalisierte Registerbeschreibung
    :return: Exit-Code 0

    """
    print_register_table(regs)
    return 0


def cmd_groups(norm: dict[str, Any], regs: dict[str, dict[str, Any]]) -> int:
    """Offline-Befehl: Gruppenuebersicht der Definition anzeigen.

    :param norm: normalisierte Gesamtdefinition
    :param regs: normalisierte Registerbeschreibung
    :return: Exit-Code 0

    """
    print_groups(norm, regs)
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    """Unit-ID automatisch ermitteln und ausgeben.

    :param args: geparste CLI-Argumente (``target``, ``port``, ``baud``)
    :return: 0 bei gefundenem Geraet, sonst 1

    """
    device_id = GoodWeModbusClient.detect_device_id(args.target, args.port, args.baud)
    if device_id is None:
        print("Kein Gerät gefunden.", file=sys.stderr)
        return 1
    print(f"Gerät antwortet mit Unit-ID {device_id}")
    return 0


def cmd_get(client: GoodWeModbusClient, args: argparse.Namespace) -> int:
    """Einzelne Register per Namen lesen und den Daten-Cache ausgeben.

    :param client: geoeffneter Client
    :param args: geparste CLI-Argumente (``names``, ``raw``)
    :return: 0 bei Erfolg, 1 bei Lesefehler

    """
    data = client.read_registers_by_names(args.names, raw=args.raw)
    if data is None:
        print("Lesen fehlgeschlagen (Verbindungsfehler).", file=sys.stderr)
        return 1
    missing = [n for n in args.names if n not in data]
    print(json.dumps(client.data, indent=2, ensure_ascii=False))
    if missing:
        print("Vom Gerät nicht unterstützt / abgelehnt: " + ", ".join(missing), file=sys.stderr)
    return 0


def cmd_summary(client: GoodWeModbusClient, args: argparse.Namespace) -> int:
    """Summary-Register lesen und ausgeben (optional wiederholt via ``--watch``).

    :param client: geoeffneter Client
    :param args: geparste CLI-Argumente (``json``, ``raw``, ``watch``)
    :return: 0 bei Erfolg, 1 bei Fehler ohne Watch, 1 ohne summary-Block

    """
    if not client.summary_keys:
        print("In dieser Registerdefinition ist kein 'summary'-Block definiert.", file=sys.stderr)
        return 1

    def print_once(data):
        return _print_dataset(data, client, args.json, args.watch,
                              lambda: print_summary(client.data, client.regs, client.summary_keys))

    return _repeat_until_done(
        lambda: client.read_registers_by_names(client.summary_keys, raw=args.raw),
        print_once, args.watch,
    )


def cmd_status(client: GoodWeModbusClient, args: argparse.Namespace) -> int:
    """Register einer Gruppenauswahl lesen und gruppiert ausgeben (optional ``--watch``).

    :param client: geoeffneter Client
    :param args: geparste CLI-Argumente (``json``, ``raw``, ``group``,
    ``all``, ``watch``)
    :return: 0 bei Erfolg, 1 bei Fehler ohne Watch

    """
    groups = None
    if args.all and client.groups:
        groups = list(client.groups.keys())
    elif args.group:
        groups = args.group

    def print_once(data):
        return _print_dataset(data, client, args.json, args.watch,
                              lambda: print_status(client.data, client.regs))

    return _repeat_until_done(
        lambda: client.read_all_blocks(raw=args.raw, groups=groups),
        print_once, args.watch,
    )


def _print_dataset(data, client: GoodWeModbusClient, as_json: bool, watch, text_output) -> int | None:
    """Ein Leseergebnis ausgeben.

    :param data: Ergebnis des Lesens oder None bei Fehler
    :param client: Client (fuer den vollstaendigen Wertecache)
    :param as_json: JSON- statt Textausgabe
    :param watch: aktuelles Watch-Intervall (None/0 = einmalig)
    :param text_output: argumentlose Funktion fuer die Textausgabe
    :return: Exit-Code (1 bei Fehler ohne Watch) oder None (Zyklus erfolgreich)

    """
    if data is None:
        print("Lesen fehlgeschlagen (Verbindungsfehler).", file=sys.stderr)
        return None if watch else 1
    if not client.data:
        print("Keine Register lesbar (Gerät lehnt alle Adressen ab – Unit-ID/Modell prüfen).",
              file=sys.stderr)
        return None if watch else 1
    if as_json:
        print(json.dumps(client.data, indent=2, ensure_ascii=False))
    else:
        text_output()
    return None


def cmd_write(client: GoodWeModbusClient, name: str, value: str) -> int:
    """Register schreiben (Befehle ``set``/``start``/``stop``).

    :param client: geoeffneter Client
    :param name: Registernamen
    :param value: Schreibwert (Zahl, Enum-Label oder "HH:MM")
    :return: 0 bei Erfolg, 1 bei Schreibfehler

    """
    ok = client.write(name, value)
    print("OK" if ok else "Schreiben fehlgeschlagen.", file=None if ok else sys.stderr)
    return 0 if ok else 1


# ======================================================================
# 3. Argument-Parser und Einstiegspunkt
# ======================================================================

def _add_watch_arg(parser: argparse.ArgumentParser) -> None:
    """Option ``--watch`` zu einem Unterbefehl-Parser hinzufuegen.

    :param parser: Unterbefehl-Parser
    :return: None (Parser wird modifiziert)

    """
    parser.add_argument("--watch", type=float, metavar="SEK",
                        help="Wiederholt alle SEK Sekunden lesen")


def _add_raw_json_args(parser: argparse.ArgumentParser) -> None:
    """Optionen ``--json`` und ``--raw`` zu einem Unterbefehl-Parser hinzufuegen.

    :param parser: Unterbefehl-Parser
    :return: None (Parser wird modifiziert)

    """
    parser.add_argument("--json", action="store_true", help="Ausgabe als JSON")
    parser.add_argument("--raw", action="store_true", help="Rohwerte statt dekodierter Werte")


def build_parser(writable: list[str]) -> argparse.ArgumentParser:
    """Den vollstaendigen CLI-Parser inkl. aller Unterbefehle aufbauen.

    :param writable: Namen schreibbarer Register (als choices fuer ``set``)
    :return: fertig konfigurierter ``ArgumentParser``

    """
    parser = argparse.ArgumentParser(
        description="Universelles GoodWe Modbus Tool (Wallbox / Inverter)",
        epilog=("Schreibbare Register: " + ", ".join(writable)) if writable else None,
    )
    parser.add_argument("target", help="IP/Hostname (TCP), serieller Port (z.B. COM3) oder '-' für Offline-Befehle")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"TCP-Port (Default {DEFAULT_PORT})")
    parser.add_argument("--device-id", "--unit", type=int, default=DEFAULT_UNIT,
                        help=f"Modbus Device-ID / Unit-ID (Default {DEFAULT_UNIT})")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD,
                        help=f"Baudrate bei serieller Verbindung (Default {DEFAULT_BAUD})")
    parser.add_argument("--registers", metavar="FILE", required=True,
                        help="Pfad zur YAML/JSON Registerdefinition (Pflicht)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Ausführliche Debug-Ausgaben aktivieren")

    sub = parser.add_subparsers(dest="cmd", required=True)

    status = sub.add_parser("status", help="Register auslesen")
    _add_raw_json_args(status)
    status.add_argument("--group", nargs="+", help="Nur bestimmte Gruppen ausgeben")
    status.add_argument("--all", action="store_true", help="Alle Gruppen auslesen (auch optionale)")
    _add_watch_arg(status)

    summary = sub.add_parser("summary", help="Wichtigste Werte anzeigen (falls in YAML definiert)")
    _add_raw_json_args(summary)
    _add_watch_arg(summary)

    get = sub.add_parser("get", help="Einzelne Register per Name lesen")
    get.add_argument("names", nargs="+", help="Namen der Register")
    get.add_argument("--raw", action="store_true", help="Rohwerte ausgeben")

    dump = sub.add_parser("dump", help="Adressbereich roh auslesen")
    dump.add_argument("start", type=lambda x: int(x, 0), help="Startadresse (dezimal oder 0x...)")
    dump.add_argument("end", type=lambda x: int(x, 0), help="Endadresse (inklusive)")
    _add_watch_arg(dump)

    sub.add_parser("scan", help="Unit-ID automatisch erkennen")
    sub.add_parser("groups", help="Verfügbare Registergruppen der YAML anzeigen")
    sub.add_parser("registers", help="Tabelle aller Register der YAML anzeigen")
    sub.add_parser("start", help="Ladevorgang starten (Reg. charging_switch = start)")
    sub.add_parser("stop", help="Ladevorgang stoppen (Reg. charging_switch = stop)")

    write_cmd = sub.add_parser("set", help="Register schreiben (RW)")
    if writable:
        write_cmd.add_argument("name", choices=writable, help="Register Name")
    else:
        write_cmd.add_argument("name", help="Register Name")
    write_cmd.add_argument("value", help="Neuer Wert (Zahl, Enum-Name/-Wert oder HH:MM)")

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI-Einstiegspunkt: Definition laden, Parser bauen, Befehl ausfuehren.

    :param argv: Argumentliste (None = ``sys.argv[1:]``)
    :return: Prozess-Exit-Code (0 ok, 1 Geraete-/Lesefehler, 2 Eingabefehler)

    """
    # Die Registerdefinition wird vor dem vollständigen Parsen benötigt,
    # damit "set" die schreibbaren Namen als choices anbieten kann.
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--registers", metavar="FILE", required=True)
    known, _unknown = pre.parse_known_args(argv)

    try:
        definition = load_definition(known.registers)
        norm = normalize(definition)
    except Exception as exc:
        print(f"Fehler beim Laden der Registerdefinition '{known.registers}': {exc}", file=sys.stderr)
        return 2

    regs = norm["registers"]
    writable = sorted(
        name for name, r in regs.items()
        if r["access"] == "RW" and not r.get("protected") and r["len"] == 1
    )

    args = build_parser(writable).parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s: %(message)s",
    )

    # Offline-Befehle (benötigen kein Gerät)
    if args.cmd == "registers":
        return cmd_registers(regs)
    if args.cmd == "groups":
        return cmd_groups(norm, regs)
    if args.target == "-":
        print("Für diesen Befehl wird eine IP-Adresse oder ein COM-Port benötigt.", file=sys.stderr)
        return 2

    if args.cmd == "scan":
        return cmd_scan(args)

    client = GoodWeModbusClient(
        target=args.target, port=args.port, device_id=args.device_id,
        baud=args.baud, definition=definition,
    )
    try:
        if args.cmd == "dump":
            return run_dump(client, regs, args.start, args.end, args.watch)
        if args.cmd == "get":
            return cmd_get(client, args)
        if args.cmd == "summary":
            return cmd_summary(client, args)
        if args.cmd == "status":
            return cmd_status(client, args)
        if args.cmd in ("start", "stop"):
            return cmd_write(client, "charging_switch", args.cmd)
        if args.cmd == "set":
            return cmd_write(client, args.name, args.value)
        print("Unbekannter Befehl", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 2
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
