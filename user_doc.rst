==========
GoodWe ESA
==========

.. note:: ``priv_goodwe_esa`` ist ein privates Plugin (Präfix ``priv_``).
   Die Referenz in ``etc/plugin.yaml``, den Items und in Logics erfolgt immer
   über den vollen Namen ``priv_goodwe_esa``.

Lesen und Schreiben von Werten eines **GoodWe ESA / Hybrid-EMS** Wechs­richters
sowie einer **GoodWe Wallbox** über **Modbus TCP**.

Die Registerbeschreibung liegt in datengetriebenen YAML-Dateien
(``registers_inverter.yaml`` / ``registers_charger.yaml``). Alle Register einer
Definition können wahlweise gelesen und – sofern als ``RW`` markiert – auch
geschrieben werden.


==============
Funktionsweise
==============

Das Plugin stellt eine einzelne Verbindung zum Gerät her. Der zentrale
Bus-Poll liest **nur die Blöcke, die die Register der fälligen Items
enthalten** – der generische Client (``goodwe_client.py``) plant die Adressen
zu wenigen Modbus-Block-Lesevorgängen (kleine Adresslücken werden überbrückt,
bekanntermaßen abgelehnte Adressen übersprungen). Dekodierte Werte und Rohwerte
stammen aus demselben Durchlauf und werden **im Client gecacht**
(``data``/``data_raw``); das Plugin und das Webinterface greifen ausschließlich
auf diesen Cache zu, eine zweite Kopie gibt es nicht. Sind keine Items fällig,
findet kein Busverkehr statt.

Das **Bus-Leseintervall** leitet sich aus den Item-Intervallen ab: es beträgt
die **Hälfte des kürzesten** ``goodwe_read_cycle`` (mindestens 1 s), analog zum
Referenzplugin ``shng_viessmann3e_plugin``. Ohne explizite Item-Zyklen wird die
Hälfte von ``poll_cycle`` verwendet.

- Items referenzieren ein Register über das Attribut ``goodwe_register``.
- ``goodwe_read_cycle`` bestimmt, **wann ein Item fällig ist** – erst dann wird
  sein Register (im minimalen Block) gelesen und das Item aktualisiert
  (0 = ``poll_cycle``). Das kleinste Intervall bestimmt den Bus-Lesetakt.
- ``read_all_at_init: True`` liest beim Start einmal **alle** lesbaren Register
  und befüllt sofort alle Items; danach gilt wieder das fälligkeitsbasierte
  Teil-Lesen. Bei ``False`` werden alle Items beim Start nur „scharf
  geschaltet" und erhalten ihren Wert beim ersten Fälligwerden.
- Geänderte Item-Werte werden bei ``goodwe_write: True`` zurück ins Gerät
  geschrieben (Loop-Schutz über den Plugin-Caller).
- Das Webinterface zeigt alle Register der gewählten Definition gruppiert nach
  Registergruppen an.

Die Instanziierung des Modbus-Clients erfolgt erst in ``run()``, d.h. beim Start
des Plugins.


===============
Voraussetzungen
===============

- SmartHomeNG >= 1.12.0
- Python >= 3.12
- Modbus-Zugriff auf das Gerät (Wechselrichter/Wallbox muss Modbus TCP aktiviert haben)

Erforderliche Python-Pakete (siehe ``requirements.txt``)::

    pymodbus >= 3.6
    pyyaml >= 6.0

Der Modbus-Zugang des Wechselrichters muss am Datenlogger / am Wechselrichter
aktiviert sein. Die Unit-ID ist je nach Gerät typischerweise ``247``.


=============
Konfiguration
=============

Da ``multi_instance: true`` gesetzt ist, muss die Konfiguration eine ``class``
und mindestens einen Instanznamen enthalten. Die Parameter stehen innerhalb der
Instanz.

**etc/plugin.yaml**

.. code-block:: yaml

    priv_goodwe_esa:
        class: GoodWeESA
        # ---- Instanzname frei wählbar, hier "ehaus" ----
        ehaus:
            device_type: INVERTER
            host: 192.168.2.18
            port: 502
            unit_id: 247
            poll_cycle: 30

.. note:: Mit einem zweiten Eintrag (z. B. ``wallbox:``) lässt sich parallel eine
   weitere Instanz für die Wallbox mit ``device_type: CHARGER`` betreiben.


=========
Parameter
=========

.. csv-table::
   :header: "Parameter", "Typ", "Default", "Beschreibung"
   :widths: 22, 8, 20, 50

   "``class``", "", "", "Name der Plugin-Klasse, immer ``GoodWeESA``."
   "``device_type``", "str", "``INVERTER``", "Gerätetyp mit gültiger Werteliste: ``INVERTER`` (lädt ``registers_inverter.yaml``) oder ``CHARGER`` (lädt ``registers_charger.yaml``)."
   "``pause_item``", "str", "``''``", "Item, über das das Plugin gestartet/gestoppt wird (``False`` = läuft). Leer lassen, wenn nicht benötigt."
   "``host``", "str", "``192.168.0.1``", "IP-Adresse oder Hostname des Geräts (Modbus TCP)."
   "``port``", "int", "``502``", "TCP-Port des Modbus-Servers."
   "``unit_id``", "int", "``247``", "Modbus Unit-/Device-/Slave-ID."
   "``timeout``", "float", "``3``", "Timeout in Sekunden für Modbus-Anfragen."
   "``poll_cycle``", "int", "``30``", "Standard-Aktualisierungsintervall der Items in Sekunden. Der tatsächliche Bus-Lesetakt ist die Hälfte des kürzesten Item-Zyklus (mind. 1 s); pro Bus-Poll werden nur die Blöcke der fälligen Items gelesen."
   "``read_all_at_init``", "bool", "``False``", "Beim Start einmal alle lesbaren Register lesen und alle Items sofort befüllen. Danach gilt immer das fälligkeitsbasierte Teil-Lesen (nur Blöcke fälliger Items)."
   "``read_after_write_delay``", "float", "``2``", "Verzögerung in Sekunden bis zur Kontrolllesung nach einem Schreibvorgang (0 = deaktiviert)."
   "``reconnect_cycle``", "int", "``60``", "Intervall in Sekunden für Reconnect-Versuche (0 = deaktiviert). Wird nur relevant, wenn die Verbindung getrennt ist."


=====
Items
=====

Item-Attribute werden im Block ``plugin: -> priv_goodwe_esa:`` gesetzt:

.. csv-table::
   :header: "Attribut", "Typ", "Default", "Beschreibung"
   :widths: 24, 8, 14, 54

   "``goodwe_register``", "str", "-", "Name des Registers aus der Definition des gewählten ``device_type``, z. B. ``pv_total_power``."
   "``goodwe_write``", "bool", "``False``", "Änderungen am Item werden ins Gerät geschrieben (nur bei ``RW``-Registern wirksam)."
   "``goodwe_read_cycle``", "int", "``0``", "Intervall in Sekunden, in dem das Item (und damit sein Register-Block) gelesen und aktualisiert wird (0 = ``poll_cycle``). Das kleinste gesetzte Intervall bestimmt den zentralen Bus-Lesetakt (dessen Hälfte, mind. 1 s)."
   "``goodwe_raw``", "bool", "``False``", "Numerischen Rohwert liefern statt des dekodierten Wertes / Klartextes bei Enum- und skalierten Registern."
   "``goodwe_read_after_write``", "bool", "``False``", "Nach einem Schreibvorgang wird **genau dieses Register** nach ``read_after_write_delay`` Sekunden einmal zurückgelesen, um den Schreibvorgang zu verifizieren (nur wirksam bei ``goodwe_write: True``). Der Read-back läuft über einen Einmal-Scheduler-Job."

**items/example.yaml**

.. code-block:: yaml

    goodwe:
        pv_power:
            name: 'PV Leistung'
            type: num
            unit: W
            cache: True
            visu_acl: ro
            plugin:
                priv_goodwe_esa:
                    goodwe_register: pv_total_power
        battery_soc:
            name: 'Batterie SOC'
            type: num
            unit: '%'
            cache: True
            plugin:
                priv_goodwe_esa:
                    goodwe_register: soc
        work_mode:
            name: 'Betriebsmodus'
            type: str
            cache: True
            plugin:
                priv_goodwe_esa:
                    goodwe_register: work_mode
                    goodwe_raw: True        # liefert die Zahl statt des Klartextes
        # schreibbares Beispiel (Wallbox): maximale Ladeleistung vorgeben
        # und nach dem Schreiben zur Verifizierung zurücklesen
        max_power:
            name: 'Ladeleistung max'
            type: num
            unit: kW
            plugin:
                priv_goodwe_esa:
                    goodwe_register: max_power
                    goodwe_write: True
                    goodwe_read_after_write: True


=============
Registertypen
=============

Die YAML-Definitionen verwenden folgende Regestertypen:

.. csv-table::
   :header: "Typ", "Bedeutung"
   :widths: 12, 88

   "``U16``", "Unsigned 16 Bit (ein Register)"
   "``S16``", "Signed 16 Bit (ein Register)"
   "``U32``", "Unsigned 32 Bit (zwei Register)"
   "``S32``", "Signed 32 Bit (zwei Register)"
   "``U64``", "Unsigned 64 Bit (vier Register)"
   "``FLOAT``", "IEEE-754 float (zwei Register)"
   "``STR``", "String (beliebig viele Register)"
   "``TIME``", "Zeitstempel J/M, D/H, M/S"
   "``HHMM``", "Uhrzeit Stunde/Minute in einem Register"

Zusätzlich werden ``scale`` (Divisor), ``unit``, ``enum`` (Wert → Klartext),
``bits`` (Bitfeld), ``access`` (``RO``/``RW``), ``range`` und ``group``
ausgewertet.


=================
Plugin-Funktionen
=================

Die Funktionen sind in Logics/Visu über das Plugin-Objekt erreichbar:

.. csv-table::
   :header: "Funktion", "Rückgabe", "Parameter", "Beschreibung"
   :widths: 16, 8, 22, 54

   "``read_register(register)``", "str", "``register``", "Liest ein einzelnes Register und gibt den dekodierten Wert zurück."
   "``write_register(register, value)``", "bool", "``register``, ``value``", "Schreibt einen Wert in ein schreibbares Register. ``value`` als Zahl, Enum-Name/-Wert oder ``HH:MM``. Gibt ``True`` bei Erfolg zurück."

.. code-block:: python

    # Dekodierten Wert direkt lesen
    power = plugin.priv_goodwe_esa.ehaus.read_register('pv_total_power')

    # Wert schreiben (z. B. Betriebsmodus / max. Ladeleistung)
    plugin.priv_goodwe_esa.ehaus.write_register('max_power', 11)
    plugin.priv_goodwe_esa.wallbox.write_register('charge_mode', 'pv')


==================
Registerdefinition
==================

Die Registerdefinitionen sind als YAML im Plugin-Ordner hinterlegt und werden über
den Parameter ``device_type`` ausgewählt (``INVERTER`` bzw. ``CHARGER``). Aufbau
einer Definition:

.. code-block:: yaml

    groups:                      # optionale Anzeige-Gruppen mit Beschreibung
      pv: 'PV-Strings und MPPT'
    default_groups: [pv, grid]   # nur fürs CLI-Tool "status" relevant; das Plugin liest alle lesbaren Register
    summary: [pv_total_power]    # Reihenfolge für "summary"
    enums:
      work_mode: { 0: wait, 1: on_grid, 2: off_grid }
    bitfields:
      error_message: [gfci_device_check, ac_hct_check_failure, ...]
    registers:
      pv_total_power:
        addr: 35001
        type: U32
        scale: 10
        unit: W
        group: pv
      max_power:
        addr: 10029
        type: U16
        scale: 10
        unit: kW
        access: RW
        range: [14, 220]         # Rohwert-Grenzen (physikalisch 1.4..22.0 kW)
        group: config

Eine Datei kann zusätzlich feste ``blocks:`` (z. B. Wallbox) definieren; ohne
``blocks:`` werden die Leseblöcke dynamisch aus den Gruppen gebildet.
``no_read``-Register werden nie gelesen (typisch für reine Steuer-/Schreibregister).

.. note:: **Eigene Gerätetypen ergänzen:** eine passende YAML-Datei in den
   Plugin-Ordner legen, in ``__init__.py`` einen Eintrag in ``DEVICE_DEFINITIONS``
   (z. B. ``"MYDEVICE": "registers_mydevice.yaml"``) ergänzen und den neuen Namen
   in die ``valid_list`` von ``device_type`` in ``plugin.yaml`` aufnehmen.

.. tip:: Zum Prüfen einer Definition und Testen der Verbindung liegt dem
   Plugin das eigenständige Kommandozeilen-Werkzeug ``goodwe_cli.py`` bei
   (nutzt die Bibliothek ``goodwe_client.py``):

   .. code-block:: console

       python goodwe_cli.py 192.168.2.18 --unit 247 --registers registers_inverter.yaml summary
       python goodwe_cli.py 192.168.1.19 --device-id 247 --registers registers_charger.yaml status
       python goodwe_cli.py - --registers registers_inverter.yaml registers


============
Webinterface
============

Über das Plugin-Webinterface werden alle Register der geladenen Definition
gruppiert nach ``group`` angezeigt (Dekodierter Wert, Rohwert, Einheit,
Adresse, Skalierung, Schreibbarkeit). Der Kopfbereich zeigt Verbindungsstatus,
Gerät, Abfrageintervall, Anzahl Items/Register und den letzten Fehler.

Voraussetzung ist das ``http``-Modul mit aktivierter Webinterface-Funktion von
SmartHomeNG.


==============
Fehlerbehebung
==============

- **Keine Verbindung / "Verbindung fehlgeschlagen"**: IP/Port/Unit-ID prüfen;
  Modbus-Zugang am Gerät aktivieren; Firewall/Freigabe kontrollieren.
- **"unbekanntes Register ... - Item wird ignoriert"**: Der Name in
   ``goodwe_register`` existiert nicht in der zum ``device_type`` gehörenden
   ``definitionsdatei``.
   Verfügbare Namen mit ``python goodwe_cli.py - --registers <datei> registers``
   auflisten.
- **"Register ... ist schreibgeschützt"**: ``goodwe_write`` nur bei Registern mit
  ``access: RW`` verwenden.
- **Schreibbarer Wert wird abgelehnt**: Wert außerhalb ``range``/``enum`` oder
  Register umfasst mehrere Register (Schreiben nur bei einstelligen Registern).


================
Versionshistorie
================

0.9.0
    - Aufteilung des Moduls (Variante B): ``goodwe_client.py`` enthält jetzt nur
      noch die **Bibliothek** (Konstanten, Definition, Codec,
      ``ModbusTransport``, ``GoodWeModbusClient``); der komplette
      **CLI-Teil** (Ausgabehelfer, ``cmd_*``, Parser, ``main``) lebt in der
      neuen Datei ``goodwe_cli.py`` (Aufruf: ``python goodwe_cli.py ...``).
      Die Plugin-Importe sind unverändert.
    - Logger in ``goodwe_client.py`` auf ``logging.getLogger(__name__)``
      umgestellt (vorher historisch ``"goodwe_tool"``).

0.8.3
    - ``goodwe_client.py``: alle Docstrings um strukturierte ``:param:``-,
      ``:return:-`` und ``:raises:``-Abschnitte ergänzt (65 Funktionen/Methoden);
      Code unverändert (AST-Vergleich).

0.8.2
    - Fälligkeitsverwaltung vereinfacht (nach Vorbild des Referenzplugins):
      die nächste Lesezeit eines Items wird als ``nexttime`` direkt in seinem
      ``config_data``-Dict (via ``add_item``/``get_item_config``) gespeichert;
      das separate Plugin-Dict ``_next_update`` entfällt.

0.8.1
    - Doppelten Werte-Cache beseitigt: das Plugin führt keine eigenen
      ``_values``/``_raw_values`` mehr, sondern nutzt ausschließlich
      ``client.data``/``client.data_raw`` (Single Source of Truth).
      ``get_register_values()``/``get_register_raw_values()`` und das
      Webinterface geben den Client-Cache wieder.

0.8.0
    - Polling optimiert: der Bus-Poll liest nur noch die Blöcke, die die
      Register der **fälligen** Items enthalten (``read_names`` mit minimaler
      Blockplanung); ohne fällige Items findet kein Busverkehr statt.
    - ``read_all_at_init`` bedeutet nun ein bewusster Voll-Lese-Start (einmal
      ``read_all`` + alle Items befüllen), danach fälligkeitsbasiertes Teil-Lesen.
    - Register ohne gebundenes Item werden im Regelbetrieb nicht mehr gelesen
      (das Webinterface zeigt sie, bis sie über ``read_all_at_init`` oder
      ``read_register`` gefüllt werden).

0.7.1
    - ``goodwe_client.py`` architektonisch überarbeitet (verhaltensneutral):
      neue Schicht ``ModbusTransport`` (Verbindung, robuste Roh-Blockzugriffe,
      Gedächtnis für abgelehnte Adressen) unter dem ``GoodWeModbusClient``;
      ``plan_blocks`` als eigenständige Funktion; Decode/Encode in klare Helfer
      zerlegt; CLI in einzelne ``cmd_*``-Befehle und einen separaten
      ``build_parser`` aufgeteilt; Modulweite deutsche Docstrings und
      Abschnittsgliederung. Öffentliche API unverändert.

0.7.0
    - Webinterface überarbeitet (Vorbild ``shng_viessmann3e_plugin``):
      DataTables für Item- und Registertabelle (Sortieren/Suchen/Seiten,
      ``pageLength`` aus ``webif_pagelength``), Register als eine flache, nach
      Gruppe sortierbare Tabelle statt vieler Untertabellen.
    - Automatischer Seiten-Update: kombinierter Datensatz ``all_info``
      (Status + Items + Register) mit ``handleUpdatedData`` und
      Wert-Highlighting; ``update_interval`` folgt dem tatsächlichen
      Bus-Lesetakt. Einzelne Datensätze ``status_info`` / ``items_info`` /
      ``registers_info`` bleiben verfügbar.
    - Kopf-Tabelle erweitert (Zustand, Gerätetyp, Definition, Lesetakt).

0.6.1
    - Item-Handling direkt auf die SmartPlugin-API umgestellt: eigener
      ``get_item_entry``-Wrapper entfernt; Zugang über ``get_item_list()`` und
      ``get_item_config()``. ``get_bound_items()`` ist weiterhin ein eigener
      Helfer (nicht Teil von SmartPlugin), baut jetzt aber nur auf diesen
      Basis-Methoden auf.

0.6.0
    - Poll-Zyklusermittlung nach Vorbild von ``shng_viessmann3e_plugin``: das
      zentrale Bus-Leseintervall ist die Hälfte des kürzesten
      ``goodwe_read_cycle`` (mind. 1 s, sonst Hälfte von ``poll_cycle``); ``run()``
      leitet es über ``_determine_poll_cycle()`` aus den gebundenen Items ab.
    - ``poll_cycle`` ist damit das Standard-Item-Aktualisierungsintervall; pro
      Bus-Lesezyklus werden nur die fälligen Items aus dem Cache geschrieben.

0.5.0
    - Item-Attribut ``goodwe_read_after_write`` (bool, Default ``False``): bei
      ``True`` wird das betreffende Register nach einem Schreibvorgang über einen
      Einmal-Scheduler-Job (Verzögerung ``read_after_write_delay``) einzeln
      zurückgelesen und der Schreibvorgang so verifiziert.
    - Referenz: ``shng_viessmann3e_plugin`` (read-after-write-Muster).

0.4.0
    - Parameter ``read_all_at_init`` (bool, Default ``False``) wieder aufgenommen:
      beim Start werden **alle** Items befüllt; danach aktualisiert jeder Zyklus
      nur die fälligen Items gemäß ``goodwe_read_cycle``.
    - Log-Casts entfernt: Parameter und Item-Attribute werden von SmartHomeNG
      bereits typgerecht gecastet (kein ``_as_bool``/``int()``/``float()`` mehr).

0.3.0
    - Poll umgestellt: pro ``poll_cycle`` werden alle lesbaren Register **in
      Blöcken** gelesen (ein Durchlauf liefert dekodierten Wert **und** Rohwert)
      und gecacht; die Items werden daraus aktualisiert.
    - ``goodwe_read_cycle`` ist nun ein reines **Item-Aktualisierungsintervall**
      (Lese- und Schreibtakt entkoppelt).
    - Parameter ``read_all_registers`` und Attribut ``goodwe_read_at_init``
      entfernt (Voll-Lesen ist jetzt Standard); ``read_all_at_init`` bekam in
      0.4.0 eine neue Bedeutung.

0.2.0
    - Umstellung auf den generischen ``GoodWeModbusClient`` (``goodwe_client.py``)
      und datengetriebene YAML-Registerdefinitionen.
    - Parameter ``device_type`` (``INVERTER`` / ``CHARGER``) statt Dateipfad;
      die passende Registerdefinitionsdatei wird vom Plugin ausgewählt.
    - Anbindung an das SmartHomeNG-Musterplugin (``parse_item``/``update_item``,
      ``run``/``stop``, ``pause_item``); Client-Erzeugung in ``run()``.
    - Nur Modbus TCP (kein Modbus RTU / keine serielle Anbindung).
    - Plugin-Funktion ``write_register`` ergänzt.

0.1.0
    - Initiale Version.
