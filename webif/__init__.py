#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-      Michael Wenzel              wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  This file implements the web interface for the GoodWe ESA plugin.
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

import json

import cherrypy

from lib.model.smartplugin import SmartPluginWebIf


def _fmt_value(value):
    """Render an item value like the reference webif (bool lower, JSON for
    containers, '-' for None)."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return '-' if value is None else value


def _fmt_time(ts):
    return ts.strftime('%d.%m.%Y %H:%M:%S') if ts else '-'


def _fmt_access(cfg):
    """Return the access of a bound item as 'R/W', 'W', 'R' or '-'."""
    readable = bool(cfg.get('readable', True))
    if cfg.get('writable'):
        return 'R/W' if readable else 'W'
    return 'R' if readable else '-'


class WebInterface(SmartPluginWebIf):
    """Web interface of the GoodWe ESA plugin.

    Follows the SmartHomeNG plugin-webif conventions (see the Viessmann
    reference plugin): a ``base_plugin.html`` derived template, DataTables
    driven tables and JSON datasets served by :meth:`get_data_html` for the
    automatic page update.
    """

    def __init__(self, webif_dir, plugin):
        """Initialize the web interface.

        :param webif_dir: directory where the webinterface of the plugin resides
        :param plugin: instance of the plugin
        """
        self.logger = plugin.logger
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.tplenv = self.init_template_environment()

    # ------------------------------------------------------------------
    # helpers that build the data exposed to the template / datasets
    # ------------------------------------------------------------------

    def _build_register_rows(self):
        """Return a flat list of all registers (one entry per register).

        A flat structure keeps the register table sortable/filterable with a
        single DataTable; the group is carried as a column instead of separate
        sub tables.
        """
        infos = self.plugin.get_register_infos()
        labels = self.plugin.get_category_labels()
        values = self.plugin.get_register_values()
        raw_values = self.plugin.get_register_raw_values()

        rows = []
        for group in self.plugin.get_categories():
            label = labels.get(group, group)
            for key in self.plugin.get_category_registers(group):
                info = infos.get(key)
                if info is None:
                    continue
                rows.append(
                    {
                        'key': key,
                        'group': group,
                        'label': label,
                        'name': key,
                        'register': info['addr'],
                        'type': info['type'],
                        'scale': info['scale'],
                        'unit': info.get('unit', ''),
                        'writable': info['access'] == 'RW' and not info.get('protected') and info['len'] == 1,
                        'value': values.get(key),
                        'raw': raw_values.get(key),
                    }
                )
        return rows

    def _build_item_rows(self):
        """Return the register-bound items with their current value."""
        infos = self.plugin.get_register_infos()
        labels = self.plugin.get_category_labels()
        rows = []
        for item in self.plugin.get_bound_items():
            rows.append(self._item_row(item, infos, labels))
        return rows

    def _item_row(self, item, infos, labels):
        """Return the table row of one register-bound item."""
        prop = item.property
        cfg = self.plugin.get_item_config(item) or {}
        key = cfg.get('name')
        info = infos.get(key)
        if info:
            addr, unit = info['addr'], info.get('unit', '')
            group = info.get('group') or 'other'
        else:
            addr, unit, group = '-', '', '-'
        return {
            'path': prop.path,
            'type': prop.type,
            'register': key or '-',
            'addr': addr,
            'group': labels.get(group, group),
            'unit': unit,
            'cycle': int(cfg.get('cycle') or 0) or '-',
            'rw': _fmt_access(cfg),
            'value': _fmt_value(prop.value),
            'last_update': _fmt_time(prop.last_update),
            'last_change': _fmt_time(prop.last_change),
        }

    # ------------------------------------------------------------------
    # rendered pages
    # ------------------------------------------------------------------

    @cherrypy.expose
    def index(self, reload=None):
        """Build index.html for cherrypy.

        :param reload: if set, triggers a reload of the page.
        :return: contents of the template after being rendered.
        """
        tmpl = self.tplenv.get_template('index.html')

        item_rows = self._build_item_rows()
        register_rows = self._build_register_rows()

        return tmpl.render(
            plugin_shortname=self.plugin.get_shortname(),
            plugin_version=self.plugin.get_version(),
            plugin_info=self.plugin.get_info(),
            items=item_rows,
            item_count=len(item_rows),
            registers=register_rows,
            register_count=len(register_rows),
            groups=sorted({r['label'] for r in register_rows}),
            flow=self._safe_flow(),
            status=self.plugin.get_status(),
            p=self.plugin,
            webif_pagelength=self.plugin.get_parameter_value('webif_pagelength'),
        )

    # ------------------------------------------------------------------
    # datasets for the automatic page update
    # ------------------------------------------------------------------

    @cherrypy.expose
    def get_data_html(self, dataSet=None):
        """Return data to update the web page.

        The default dataset ``all_info`` bundles status, items, registers and the
        energy flow diagram in a single JSON document so one refresh keeps the page current. The
        single datasets (``status_info`` / ``items_info`` / ``registers_info``)
        are still supported and return only the respective slice.

        :param dataSet: dataset to return (standard: ``all_info``).
        :return: JSON string with the data needed to update the web page.
        """
        if dataSet == 'status_info':
            data = self._safe_status()
        elif dataSet == 'items_info':
            data = self._safe_items()
        elif dataSet == 'registers_info':
            data = self._safe_registers()
        else:
            # the diagram reads from the device, so it comes first to have the tables up to date
            flow = self._safe_flow()
            data = {
                'flow': flow,
                'status': self._safe_status(),
                'items': self._safe_items(),
                'registers': self._safe_registers(),
            }

        try:
            return json.dumps(data)
        except Exception as exc:  # noqa: BLE001 - serialization errors
            self.logger.error('get_data_html exception: {}'.format(exc))
            return '{}'

    def _safe_flow(self):
        try:
            return self.plugin.get_flow_data()
        except Exception as exc:  # noqa: BLE001
            self.logger.error('flow_info exception: {}'.format(exc))
            return None

    def _safe_status(self):
        try:
            return self.plugin.get_status()
        except Exception as exc:  # noqa: BLE001
            self.logger.error('status_info exception: {}'.format(exc))
            return {}

    def _safe_items(self):
        data = {}
        try:
            for item in self.plugin.get_bound_items():
                prop = item.property
                data[prop.path] = {
                    'value': _fmt_value(prop.value),
                    'last_update': _fmt_time(prop.last_update),
                    'last_change': _fmt_time(prop.last_change),
                }
        except Exception as exc:  # noqa: BLE001
            self.logger.error('items_info exception: {}'.format(exc))
        return data

    def _safe_registers(self):
        data = {}
        try:
            values = self.plugin.get_register_values()
            raw_values = self.plugin.get_register_raw_values()
            # iterate a snapshot to stay safe against concurrent updates
            for key, value in list(values.items()):
                data[key] = {'value': value, 'raw': raw_values.get(key, '')}
        except Exception as exc:  # noqa: BLE001
            self.logger.error('registers_info exception: {}'.format(exc))
        return data

    @cherrypy.expose
    def read_register(self, register=None):
        """Read a single register on demand from the register tab action button.

        :param register: register name (key) as shown in the register table.
        :return: JSON string ``{"success": bool, "value": ...}``.
        """
        if not register:
            return json.dumps({'success': False, 'value': None})
        try:
            value = self.plugin.read_register(str(register))
        except Exception as exc:  # noqa: BLE001
            self.logger.error("read_register '{}': {}".format(register, exc))
            return json.dumps({'success': False, 'value': None})
        if value is None:
            return json.dumps({'success': False, 'value': None})

        try:
            json.dumps(value)
        except (TypeError, ValueError):
            value = str(value)
        return json.dumps({'success': True, 'value': value})
