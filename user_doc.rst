.. index:: Plugins; goodwe
.. index:: goodwe

goodwe
======

Das Plugin liest und schreibt Werte eines **GoodWe ESA / Hybrid-Wechselrichters** oder einer
**GoodWe Wallbox** über **Modbus TCP**.

Die Register sind in den Dateien ``registers_inverter.yaml`` und ``registers_charger.yaml`` beschrieben. Alle
Register einer Datei können gelesen und, sofern als ``RW`` markiert, auch geschrieben werden.


Anforderungen
-------------

- Modbus TCP muss am Wechselrichter bzw. an der Wallbox aktiviert sein
- Python-Paket ``pymodbus``

Die Unit-ID ist je nach Gerät typischerweise ``247``.


Funktionsweise
--------------

Das Plugin nutzt eine Verbindung je Gerät und liest nur die Register, an die Items gebunden sind. Jedes dieser
Register wird mindestens alle ``poll_cycle`` Sekunden gelesen, häufiger, wenn ein Item ein kürzeres
``goodwe_read_cycle`` hat, aber nie häufiger als in der Registerdatei mit ``read_cycle`` vorgegeben. Benachbarte
Register werden zu wenigen Blockabfragen zusammengefasst.

Ein Item erhält den zuletzt gelesenen Wert in seinem eigenen Takt (``goodwe_read_cycle``, ohne Angabe
``poll_cycle``). Mit ``read_all_at_init: True`` werden beim Start einmal alle lesbaren Register gelesen und alle
Items sofort gesetzt.

Kennt das Gerät eine Adresse nicht (Modbus-Fehlercode 2), wird sie bis zum Neustart des Plugins nicht mehr
gelesen. Bei anderen Fehlercodes, etwa wenn das Gerät beschäftigt ist, versucht das Plugin es beim nächsten
Lesen erneut.

Wird ein Item mit ``goodwe_write: True`` geändert, schreibt das Plugin den Wert in das Gerät.

.. note::

    Ein Item, das zur Laufzeit mit einem bisher nicht genutzten Register angelegt wird, wird erst nach einem
    Neustart des Plugins gelesen.


Konfiguration
-------------

Die Parameter sind auf der Seite mit den Konfigurationsinformationen des Plugins beschrieben.

.. code-block:: yaml

    goodwe:
        plugin_name: goodwe
        host: 192.168.1.10
        device_type: INVERTER
        poll_cycle: 30

Für mehrere Geräte wird je ein Abschnitt mit eigenem ``instance`` angelegt:

.. code-block:: yaml

    goodwe_inverter:
        plugin_name: goodwe
        instance: dach
        host: 192.168.1.10
        device_type: INVERTER

    goodwe_charger:
        plugin_name: goodwe
        instance: wallbox
        host: 192.168.1.11
        device_type: CHARGER

``device_type`` wählt die Registerdatei: ``INVERTER`` oder ``CHARGER``.

Mit ``pause_item`` kann das Plugin über ein bool-Item angehalten (``True``) und wieder gestartet (``False``)
werden.


Items
-----

Die Attribute sind auf der Seite mit den Konfigurationsinformationen beschrieben. Bei mehreren Instanzen wird
der Instanzname angehängt, z.B. ``goodwe_register@dach``.

.. code-block:: yaml

    pv:

        leistung:
            type: num
            goodwe_register: pv_total_power
            goodwe_read_cycle: 10

        ladestand:
            type: num
            goodwe_register: soc

        betriebsart:
            type: str
            goodwe_register: work_mode

        betriebsart_zahl:
            type: num
            goodwe_register: work_mode
            # Zahl statt Klartext
            goodwe_raw: True

    wallbox:

        ladeleistung_max:
            type: num
            goodwe_register: max_power
            goodwe_write: True
            # nach dem Schreiben zur Kontrolle zurücklesen
            goodwe_read_after_write: True

Die Structs ``goodwe.inverter`` und ``goodwe.power_flow`` enthalten fertige Item-Bäume für den Wechselrichter.


Schreiben
---------

Geschrieben werden nur Register mit ``access: RW``, die aus einem einzelnen Register bestehen. Geprüft werden
der Datentyp und, wo in der Registerdatei angegeben, ``range`` bzw. ``enum``.

Skalierungen und Grenzen folgen der Registertabelle von GoodWe. Werte werden in der Einheit des Registers
geschrieben, zum Beispiel ``25`` für 25 A. Exportlimit und EMS-Leistungsvorgabe sind auf 15000 W begrenzt.

.. warning::

    Für manche Register enthält die Registerdatei keine Grenzen. Das Plugin nimmt dort jeden Wert an, der in den
    Datentyp passt. Vor dem Schreiben sollte die Bedeutung des Registers bekannt sein.


Batteriemodule
--------------

Für zwei Batteriemodule gibt es eigene Register ``module1_...`` und ``module2_...``: ``sn``,
``cells_in_series``, ``soh``, ``soc``, ``voltage``, ``power``, ``maximum_cell_voltage``, ``minimum_cell_voltage``,
``maximum_cell_temperature``, ``minimum_cell_temperature``, ``energy_charged`` und ``energy_discharged``.

Das Struct ``battery_module`` enthält die Items eines Moduls. Das Item, das es nutzt, nennt mit
``_module`` das Modul. SmartHomeNG setzt die Nummer beim Laden in Registernamen und Item-Namen ein:
aus ``goodwe_register_: module{..:_module}_soc`` wird ``goodwe_register: module1_soc``.

.. code-block:: yaml

    batterie:

        modul1:
            struct: goodwe.battery_module
            _module: 1

        modul2:
            struct: goodwe.battery_module
            _module: 2

``power`` ist beim Laden negativ. Die Summe beider Module lag im Vergleich etwa 10 % über der
Batterieleistung, die der Wechselrichter meldet. Tageswerte je Modul gibt es nicht; sie lassen sich aus
``energy_charged`` und ``energy_discharged`` bilden, z.B. mit dem Plugin ``db_addon``:

.. code-block:: yaml

    modul1:
        struct: goodwe.battery_module
        _module: 1

        energy_charged:
            today:
                type: num
                db_addon_fct: verbrauch_heute

Diese Register stehen nicht in der Registertabelle von GoodWe. Sie wurden an einer Batterie
GW8.3-BAT-D-G20 durch Vergleich mit SolarGo ermittelt; ``energy_charged`` und ``energy_discharged`` sind aus dem
Verhalten beim Laden abgeleitet.


Plugin-Funktionen
-----------------

Logiken erreichen die Funktionen über den Namen des Abschnitts in ``etc/plugin.yaml``:

.. code-block:: python

    leistung = sh.goodwe.read_register('pv_total_power')
    leistung = sh.goodwe.read_register_by_number(35001)
    sh.goodwe_charger.write_register('charge_mode', 'pv')

``read_register`` liefert den dekodierten Wert oder ``None``, ``write_register`` liefert ``True`` bei Erfolg.
Der Wert kann eine Zahl, ein Enum-Name oder -Wert oder eine Uhrzeit ``HH:MM`` sein.


Registerdateien
---------------

.. code-block:: yaml

    groups:                      # Anzeigegruppen
      pv: 'PV-Strings und MPPT'
    enums:
      work_mode: { 0: wait, 1: on_grid, 2: off_grid }
    registers:
      max_power:
        addr: 10029
        type: U16
        scale: 10                # Divisor
        unit: kW
        access: RW
        range: [14, 220]         # Grenzen des Rohwerts, hier 1,4 bis 22 kW
        group: config

Mögliche Typen sind ``U16``, ``S16``, ``U32``, ``S32``, ``U64``, ``FLOAT``, ``STR``, ``TIME`` und ``HHMM``.
Weitere Angaben sind ``bits`` (Bitfeld), ``read_cycle`` (kleinster Leseabstand), ``no_read`` (wird nie gelesen)
und feste Leseblöcke unter ``blocks``.

Zum Prüfen einer Datei und der Verbindung liegt dem Plugin das Kommandozeilenwerkzeug ``goodwe_cli.py`` bei:

.. code-block:: console

    python goodwe_cli.py 192.168.1.10 --unit 247 --registers registers_inverter.yaml summary
    python goodwe_cli.py - --registers registers_charger.yaml registers


Web-Interface
-------------

Der Kopf zeigt den Verbindungsstatus, das Gerät, den Lesetakt und den letzten Fehler. Die Reiter listen die
gebundenen Items und alle Register der geladenen Datei mit dekodiertem Wert und Rohwert. Ein Register lässt sich
dort auch einzeln abfragen.


Fehlerbehebung
--------------

- **Verbindung fehlgeschlagen**: IP, Port und Unit-ID prüfen, Modbus TCP am Gerät aktivieren.
- **Unbekanntes Register**: Der Name in ``goodwe_register`` steht nicht in der Registerdatei des
  ``device_type``. ``goodwe_cli.py - --registers <Datei> registers`` listet die Namen auf.
- **Schreiben wird abgelehnt**: Der Wert liegt außerhalb von ``range`` bzw. ``enum``, oder das Register ist
  schreibgeschützt.
