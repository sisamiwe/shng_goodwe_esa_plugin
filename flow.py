#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-      Michael Wenzel              wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.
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
"""Registers and values of the energy flow diagram shown in the web interface."""

from typing import Any

# key of the diagram data -> register
VALUES = {
    'pv_power': 'pv_total_power',
    'inverter_power': 'total_inverter_power',
    'grid_power': 'meter_total_active_power',
    'load_power': 'total_load_power',
    'backup_power': 'total_back_up_load_power',
    'battery1_power': 'battery1_power',
    'battery2_power': 'battery2_power',
    'battery_voltage': 'battery1_voltage',
    'battery_soc': 'soc',
    'battery_temperature': 'bms_package_temperature',
    'energy_day': 'pv_energy_day',
    'energy_total': 'pv_energy_total',
}
# key of a battery module -> suffix of its register module<n>_<suffix>
MODULE_VALUES = {
    'serial': 'sn',
    'voltage': 'voltage',
    'soc': 'soc',
    'temp_min': 'minimum_cell_temperature',
    'temp_max': 'maximum_cell_temperature',
    'cell_min': 'minimum_cell_voltage',
    'cell_max': 'maximum_cell_voltage',
}
MAX_STRINGS = 4
# strings shown even without voltage, so the diagram keeps its shape at night
MIN_STRINGS = 3


def _module_numbers(infos: dict) -> list[int]:
    """Return the numbers of the battery modules the register definition knows."""
    number = 1
    while f'module{number}_sn' in infos:
        number += 1
    return list(range(1, number))


def flow_registers(infos: dict) -> list[str]:
    """
    Return the readable registers the diagram needs.

    :param infos: register descriptions of the loaded definition
    :return: register names, empty if the device has no PV data (charger)
    """
    if VALUES['pv_power'] not in infos:
        return []
    names = list(VALUES.values())
    for number in range(1, MAX_STRINGS + 1):
        names += [f'pv{number}_voltage', f'pv{number}_power']
    for number in _module_numbers(infos):
        names += [f'module{number}_{suffix}' for suffix in MODULE_VALUES.values()]
    return [name for name in names if name in infos and not infos[name].get('no_read')]


def _total(*values: Any) -> Any:
    """Sum the known values, None if none is known."""
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def build_flow(infos: dict, values: dict) -> dict:
    """
    Arrange register values for the diagram.

    Signs are those of the device: ``grid_power`` > 0 feeds into the grid, ``battery_power`` > 0
    discharges, ``inverter_power`` > 0 delivers to the AC side.

    :param infos: register descriptions of the loaded definition
    :param values: decoded register values, unread registers are missing
    :return: diagram data, unknown values are None
    """
    data = {key: values.get(register) for key, register in VALUES.items()}

    strings = [
        {'voltage': values.get(f'pv{number}_voltage'), 'power': values.get(f'pv{number}_power')}
        for number in range(1, MAX_STRINGS + 1)
        if f'pv{number}_power' in infos
    ]
    while len(strings) > MIN_STRINGS and not (strings[-1]['voltage'] or strings[-1]['power']):
        strings.pop()
    data['strings'] = strings

    data['battery_power'] = _total(data.pop('battery1_power'), data.pop('battery2_power'))
    data['house_power'] = _total(data.pop('load_power'), data.pop('backup_power'))

    modules = []
    for number in _module_numbers(infos):
        module = {key: values.get(f'module{number}_{suffix}') for key, suffix in MODULE_VALUES.items()}
        # a module which is not installed has no serial number
        if module.pop('serial'):
            modules.append({'number': number, **module})
    data['modules'] = modules
    return data
