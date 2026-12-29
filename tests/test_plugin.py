"""Reading and writing of the goodwe plugin."""

import os
import threading
import unittest
from unittest import mock

from .. import DEVICE_DEFINITIONS, PLUGIN_DIR
from ..goodwe_client import GoodWeModbusClient, load_definition, normalize
from .base import ILLEGAL_DATA_ADDRESS, SERVER_DEVICE_BUSY, FakeModbus, GoodWeTestBase

DEFINITION = {
    'registers': {
        'first': {'addr': 100, 'type': 'U16'},
        'second': {'addr': 101, 'type': 'U16'},
        'third': {'addr': 102, 'type': 'U16'},
        'signed': {'addr': 200, 'type': 'S16', 'access': 'RW'},
        'scaled': {'addr': 201, 'type': 'S16', 'access': 'RW', 'scale': 10},
        'limited': {'addr': 202, 'type': 'S16', 'access': 'RW', 'range': [-100, 100]},
        'unsigned': {'addr': 203, 'type': 'U16', 'access': 'RW'},
    }
}
NAMES = ['first', 'second', 'third']


def client_with_fake() -> tuple[GoodWeModbusClient, FakeModbus]:
    """Client of :data:`DEFINITION` talking to a fake device."""
    client = GoodWeModbusClient('192.0.2.1', definition=DEFINITION)
    modbus = FakeModbus()
    client._transport._client = modbus
    return client, modbus


class TestRejectedAddresses(unittest.TestCase):
    def test_unknown_address_is_not_read_again(self) -> None:
        client, modbus = client_with_fake()
        modbus.rejected[101] = ILLEGAL_DATA_ADDRESS
        decoded, _raw = client.read_names(NAMES)
        self.assertEqual({'first': 0, 'third': 0}, decoded)

        modbus.reads.clear()
        client.read_names(NAMES)
        self.assertFalse([1 for start, count in modbus.reads if start <= 101 < start + count and count == 1])

    def test_temporary_rejection_is_retried(self) -> None:
        client, modbus = client_with_fake()
        modbus.words.update({100: 1, 101: 2, 102: 3})
        modbus.rejected[101] = SERVER_DEVICE_BUSY
        decoded, _raw = client.read_names(NAMES)
        self.assertEqual({'first': 1, 'third': 3}, decoded)

        del modbus.rejected[101]
        decoded, _raw = client.read_names(NAMES)
        self.assertEqual({'first': 1, 'second': 2, 'third': 3}, decoded)


class TestWriting(unittest.TestCase):
    def test_negative_value_is_written_as_twos_complement(self) -> None:
        client, modbus = client_with_fake()
        self.assertTrue(client.write('signed', -500))
        self.assertTrue(client.write('scaled', '-1.5'))
        self.assertEqual([(200, 0xFE0C), (201, 0xFFF1)], modbus.writes)
        decoded, _raw = client.read_names(['signed', 'scaled'])
        self.assertEqual({'signed': -500, 'scaled': -1.5}, decoded)

    def test_values_outside_the_type_or_range_are_rejected(self) -> None:
        client, modbus = client_with_fake()
        for name, value in (('signed', 32768), ('signed', -32769), ('limited', -101), ('unsigned', -1)):
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                client.write(name, value)
        self.assertEqual([], modbus.writes)


class TestNoRead(unittest.TestCase):
    def test_write_only_register_is_never_part_of_a_read(self) -> None:
        # reading charging_switch of the charger stops a running charge
        definition = load_definition(os.path.join(PLUGIN_DIR, DEVICE_DEFINITIONS['CHARGER']))
        client = GoodWeModbusClient('192.0.2.1', definition=definition)
        modbus = FakeModbus()
        client._transport._client = modbus
        switch = client.regs['charging_switch']['addr']
        names = [name for name, reg in client.regs.items() if not reg.get('no_read')]
        client.read_names(names)
        self.assertTrue(modbus.reads)
        self.assertFalse([(a, n) for a, n in modbus.reads if a <= switch < a + n])


class TestDefinitions(unittest.TestCase):
    def test_shipped_definitions_load(self) -> None:
        for filename in DEVICE_DEFINITIONS.values():
            with self.subTest(filename=filename):
                definition = normalize(load_definition(os.path.join(PLUGIN_DIR, filename)))
                self.assertTrue(definition['registers'])


class TestPlugin(GoodWeTestBase):
    ITEMS = """
    soc:
        type: num
        goodwe_register: soc
    limit:
        type: num
        goodwe_register: l1_phase_export_limit
        goodwe_write: True
    """

    def test_items_get_the_values_of_the_device(self) -> None:
        rig, modbus = self.load(self.ITEMS)
        address = rig.plugin.get_register_infos()['soc']['addr']
        modbus.words[address] = 55
        rig.plugin._reg_next = dict.fromkeys(rig.plugin._reg_next, 0)
        rig.plugin._poll()
        self.assertEqual(55, rig.item('soc')())

    def test_register_is_read_at_the_cycle_of_its_fastest_item_and_updates_all(self) -> None:
        rig, modbus = self.load("""
            fast:
                type: num
                goodwe_register: soc
                goodwe_read_cycle: 5
            slow:
                type: num
                goodwe_register: soc
                goodwe_read_cycle: 90
            """)
        self.assertEqual({'soc': 5}, rig.plugin._reg_cycle)
        modbus.words[rig.plugin.get_register_infos()['soc']['addr']] = 55
        rig.plugin._poll()
        self.assertEqual(0, rig.item('fast')())
        rig.plugin._reg_next = dict.fromkeys(rig.plugin._reg_next, 0)
        rig.plugin._poll()
        self.assertEqual((55, 55), (rig.item('fast')(), rig.item('slow')()))

    def test_read_all_at_init_reads_the_bound_registers_and_sets_the_items(self) -> None:
        rig, modbus = self.load(self.ITEMS, read_all_at_init=True)
        bound = {rig.plugin.get_item_config(item)['name'] for item in rig.plugin.get_bound_items()}
        infos = rig.plugin.get_register_infos()
        read = {a for start, count in modbus.reads for a in range(start, start + count)}
        self.assertTrue(read)
        self.assertLessEqual({infos[name]['addr'] for name in bound}, read)
        self.assertLess(len(read), 20)
        self.assertEqual(bound, set(rig.plugin.get_register_values()))

    def test_item_change_is_written_to_the_device(self) -> None:
        rig, modbus = self.load(self.ITEMS)
        rig.item('limit')(-1000, 'test')
        address = rig.plugin.get_register_infos()['l1_phase_export_limit']['addr']
        self.assertEqual([(address, 0x10000 - 1000)], modbus.writes)


class TestConnection(GoodWeTestBase):
    ITEMS = """
    soc:
        type: num
        goodwe_register: soc
        goodwe_read_cycle: 5
    """

    def test_unreachable_device_is_tried_once_per_reconnect_cycle_and_reported_once(self) -> None:
        rig, modbus = self.load(self.ITEMS, reconnect_cycle=60)
        plugin = rig.plugin
        plugin.disconnect()
        modbus.connect = mock.Mock(return_value=False)
        plugin.client._transport._create_client = lambda: modbus
        plugin._reg_next = dict.fromkeys(plugin._reg_next, 0)

        with mock.patch(f'{type(plugin).__module__}.time.monotonic') as clock:
            with self.assertLogs(plugin.logger.name, 'WARNING') as logs:
                for second in range(1000, 1180, 5):
                    clock.return_value = second
                    plugin._poll()
                    plugin._reconnect()
            self.assertEqual(3, modbus.connect.call_count)
            self.assertEqual(1, len(logs.output))

            modbus.connect.return_value = True
            modbus.words[plugin.get_register_infos()['soc']['addr']] = 55
            clock.return_value = 1180
            plugin._poll()
        self.assertEqual(55, rig.item('soc')())

    def test_failed_connect_leaves_no_error_of_pymodbus_in_the_log(self) -> None:
        # nothing listens on port 1 of this machine
        client = GoodWeModbusClient('127.0.0.1', port=1, definition=DEFINITION, timeout=0.5)
        with self.assertNoLogs(level='INFO'):
            self.assertFalse(client.open())
        self.assertTrue(client.connect_error)

    def test_write_without_connection_does_not_block(self) -> None:
        client, modbus = client_with_fake()
        client.close()
        modbus.connect = lambda: True
        client._transport._create_client = lambda: modbus
        results: list[bool] = []
        thread = threading.Thread(target=lambda: results.append(client.write('unsigned', 7)), daemon=True)
        thread.start()
        thread.join(5)
        self.assertEqual([True], results)


class TestInverterDefinition(unittest.TestCase):
    """Values of the shipped inverter definition, after the register table of GoodWe."""

    def setUp(self) -> None:
        definition = load_definition(os.path.join(PLUGIN_DIR, DEVICE_DEFINITIONS['INVERTER']))
        self.client = GoodWeModbusClient('192.0.2.1', definition=definition)
        self.modbus = FakeModbus()
        self.client._transport._client = self.modbus

    def test_scaled_settings_are_written_in_their_unit(self) -> None:
        for name, value, word in (
            ('battery1_charge_voltage_max', 450, 4500),
            ('battery1_charge_current_max', 25, 250),
            ('battery1_discharge_current_max', 25, 250),
            ('start_charge_soc', 20, 200),
            ('stop_charge_soc', 80, 800),
            ('export_power_limit_parameter_47510', 15000, 15000),
            ('ems_power_set_47512', 15000, 15000),
        ):
            with self.subTest(name=name):
                self.assertTrue(self.client.write(name, value))
                self.assertEqual((self.client.regs[name]['addr'], word), self.modbus.writes[-1])

    def test_values_outside_the_range_are_rejected(self) -> None:
        for name, value in (
            ('battery1_charge_current_max', 301),
            ('battery1_soc_under_min', 101),
            ('export_power_limit_parameter_47510', -1),
            ('ems_power_mode_47511', 13),
            ('export_power_limit_parameter_47510', 15001),
            ('ems_power_set_47512', 15001),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.client.write(name, value)
        self.assertEqual([], self.modbus.writes)

    def test_ems_mode_is_written_by_name_or_number(self) -> None:
        self.client.write('ems_power_mode_47511', 'charge_battery')
        self.client.write('ems_power_mode_47511', 1)
        self.assertEqual([(47511, 11), (47511, 1)], self.modbus.writes)

    def test_temperatures_are_signed(self) -> None:
        address = self.client.regs['bms_package_temperature']['addr']
        for word, expected in ((0xFFCE, -5.0), (215, 21.5), (0xFFFF, None)):
            with self.subTest(word=word):
                self.modbus.words[address] = word
                decoded, _raw = self.client.read_names(['bms_package_temperature'])
                self.assertEqual(expected, decoded['bms_package_temperature'])
