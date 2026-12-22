"""
Shared test setup for the goodwe plugin: a fake pymodbus client answering like a device and a plugin loaded by
the real SmartHomeNG loader.
"""

import tempfile
import unittest
from typing import Any

from tests.sdp_harness import PluginRig, load_plugin

from .. import GoodWeESA

#: module of the plugin, e.g. ``plugins.goodwe``
PACKAGE = GoodWeESA.__module__
PARAMS: dict[str, Any] = {
    'host': '192.0.2.1',
    'port': 502,
    'unit_id': 247,
    'timeout': 1.0,
    'poll_cycle': 60,
    'device_type': 'INVERTER',
    'read_all_at_init': False,
    'read_after_write_delay': 0.0,
    'reconnect_cycle': 0,
}

ILLEGAL_DATA_ADDRESS = 2
SERVER_DEVICE_BUSY = 6


class FakeResponse:
    """Answer of :class:`FakeModbus`: registers, or an error with *exception_code*."""

    def __init__(self, registers: list[int] | None = None, exception_code: int | None = None) -> None:
        self.registers = registers or []
        if exception_code is not None:
            self.exception_code = exception_code

    def isError(self) -> bool:
        return hasattr(self, 'exception_code')


class FakeModbus:
    """
    Replaces the pymodbus client.

    :attr:`words` holds the register contents (missing ones read as 0), :attr:`rejected` maps addresses to the
    exception code of each read touching them, :attr:`reads` and :attr:`writes` record the requests.
    """

    def __init__(self) -> None:
        self.words: dict[int, int] = {}
        self.rejected: dict[int, int] = {}
        self.reads: list[tuple[int, int]] = []
        self.writes: list[tuple[int, int]] = []

    def read_holding_registers(self, address: int, count: int, device_id: int = 0) -> FakeResponse:
        self.reads.append((address, count))
        for offset in range(count):
            if address + offset in self.rejected:
                return FakeResponse(exception_code=self.rejected[address + offset])
        return FakeResponse([self.words.get(address + offset, 0) for offset in range(count)])

    def write_register(self, address: int, value: int, device_id: int = 0) -> FakeResponse:
        if not 0 <= value <= 0xFFFF:
            raise ValueError(f'not a 16 bit word: {value}')
        self.writes.append((address, value))
        self.words[address] = value
        return FakeResponse()

    def close(self) -> None:
        pass


class GoodWeTestBase(unittest.TestCase):
    """Base class providing :meth:`load`."""

    def load(self, items: str, **params: Any) -> tuple[PluginRig, FakeModbus]:
        """
        Load the plugin through ``lib.plugin``, create the items and start it against a :class:`FakeModbus`.

        :param items: item tree as YAML text
        :param params: plugin parameters overriding :data:`PARAMS`
        :return: the rig holding the plugin and the fake device
        """
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        rig = load_plugin(directory.name, PACKAGE, 'GoodWeESA', items, params={**PARAMS, **params}, section='goodwe')
        modbus = FakeModbus()
        create_client = rig.plugin._create_client

        def create_with_fake() -> bool:
            created = create_client()
            rig.plugin.client._transport._client = modbus
            return created

        rig.plugin._create_client = create_with_fake
        rig.plugin.run()
        self.addCleanup(rig.plugin.stop)
        return rig, modbus
