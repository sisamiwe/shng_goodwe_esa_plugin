"""Data of the energy flow diagram of the web interface."""

import unittest

from .base import GoodWeTestBase


def _words(text: str, length: int) -> list[int]:
    data = text.encode('ascii').ljust(length * 2, b'\x00')
    return [(data[i] << 8) | data[i + 1] for i in range(0, length * 2, 2)]


class TestGoodWeFlow(GoodWeTestBase):
    def flow(self, words: dict[int, int], **params: str) -> dict:
        rig, modbus = self.load('dummy:\n  type: num\n', **params)
        modbus.words.update(words)
        return rig.plugin.get_flow_data()

    def test_signs_and_sums(self):
        data = self.flow(
            {
                35182: 0xFFFF,  # battery1_power -1591, S32
                35183: 0xF9C9,
                36025: 0xFFFF,  # meter_total_active_power -3911, S32
                36026: 0xF0B9,
                35170: 8,  # total_back_up_load_power
                35172: 2366,  # total_load_power
                37007: 9,  # soc
            }
        )
        self.assertEqual(data['battery_power'], -1591)
        self.assertEqual(data['grid_power'], -3911)
        self.assertEqual(data['house_power'], 2374)
        self.assertEqual(data['battery_soc'], 9)

    def test_unused_fourth_string_is_hidden(self):
        data = self.flow({35103: 3463, 35106: 139})
        self.assertEqual(len(data['strings']), 3)
        self.assertEqual(data['strings'][0], {'voltage': 346.3, 'power': 139})

    def test_connected_fourth_string_is_shown(self):
        self.assertEqual(len(self.flow({35115: 3000})['strings']), 4)

    def test_only_installed_modules(self):
        words = {22000 + i: word for i, word in enumerate(_words('SERIAL1', 10))}
        words[23028] = 8105  # module1_voltage
        data = self.flow(words)
        self.assertEqual([module['number'] for module in data['modules']], [1])
        self.assertEqual(data['modules'][0]['voltage'], 810.5)

    def test_charger_has_no_diagram(self):
        self.assertIsNone(self.flow({}, device_type='CHARGER'))


if __name__ == '__main__':
    unittest.main()
