"""Pause item handling of the goodwe plugin."""

import unittest

from tests.pause_item_contract import PauseItemContract

from .base import PACKAGE, PARAMS


class TestGoodWePauseItem(PauseItemContract, unittest.TestCase):
    CLASS_PATH = PACKAGE
    CLASS_NAME = 'GoodWeESA'
    PARAMS = PARAMS
    MULTI_INSTANCE = True
