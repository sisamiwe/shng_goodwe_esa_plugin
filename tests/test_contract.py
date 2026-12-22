"""Contract tests of the goodwe plugin."""

from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest

from .. import GoodWeESA
from .base import PARAMS


class TestGoodWeContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = GoodWeESA
    PLUGIN_INIT_PARAMS = {**PARAMS, 'pause_item': ''}
    ITEM_ATTR_SETS = [
        {'goodwe_register': 'pv_total_power'},
        {'goodwe_register': 'pv_total_power', 'goodwe_read_cycle': 10},
    ]
