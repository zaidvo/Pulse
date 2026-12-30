import logging
import os

import requests

from odoo import api, models
from odoo.exceptions import UserError

from odoo.addons.central_to_till.models.sync_change import _checked_uuid
from odoo.addons.pos_sync.monitor import reason

_logger = logging.getLogger(__name__)
CHANNEL = 'Salespeople'


class CentralSyncChange(models.Model):
    _inherit = 'central.sync.change'

    @api.model
    def _pull_once(self, limit=100):
        applied = super()._pull_once(limit=limit)
        history = self.env['pos.sync.activity'].sudo()
        catalog = history.search([('config_id', '=', int(os.environ['POS_SYNC_CONFIG'])),
                                  ('channel', '=', 'Catalog')], limit=1)
        # Central is unreachable or the catalog is still downloading.
        if not catalog.successful:
            return applied
        # Same lock as the catalog download. Taking it twice is harmless.
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(%s, %s)',
                            [0x4332544C, int(os.environ['POS_SYNC_CONFIG'])])
        if not self.env.cr.fetchone()[0]:
            return applied
        return applied + self._pull_salespeople()

    @api.model
    def _pull_salespeople(self):
        """Compare the till with Central's whole list, so nothing can be missed."""
        activity = self.env['pos.sync.activity']
        try:
            with open('/run/secrets/pos_sync_key', encoding='utf8') as f:
                token = f.read().strip()
            res = requests.get(
                os.environ['POS_SYNC_URL'].rstrip('/') + '/api/sync/v1/salespeople',
                headers={'Authorization': 'Bearer ' + token}, timeout=(5, 25), allow_redirects=False)
            if res.status_code == 404:
                raise UserError('Waiting for central upgrade: install Salesperson Sync')
            if res.status_code != 200:
                raise UserError('Sync HTTP %s' % res.status_code)
            body = res.json()
            with self.env.cr.savepoint():
                changes = self._apply_salespeople(body['salespeople'])
        except Exception as exc:
            # Never undo or block the product download.
            _logger.warning('Salespeople download failed: %s: %s', type(exc).__name__, exc)
            message = str(exc) if isinstance(exc, UserError) else (
                'Transport or response error' if isinstance(exc, (requests.RequestException, ValueError)) else '')
            activity._record(CHANNEL, reason(message))
            return 0
        activity._record(CHANNEL, 'Salespeople checked with central.', True)
        if changes:
            self.env['pos.config']._notify_till_catalog()
        return changes

    @api.model
    def _apply_salespeople(self, people):
        if not isinstance(people, list):
            raise ValueError('Invalid salespeople list')
        wanted = {}
        for person in people:
            if not isinstance(person['name'], str) or not person['name'].strip():
                raise ValueError('Invalid salesperson name')
            wanted[_checked_uuid(person['sync_uuid'])] = person['name']
        company = self._catalog_company()
        Employee = self.env['hr.employee'].sudo().with_company(company).with_context(
            active_test=False, tracking_disable=True, central_to_till_applying=True)
        known = {e.sync_uuid: e for e in Employee.search([('sync_uuid', 'in', list(wanted))])}
        changes = 0
        for key, name in wanted.items():
            employee = known.get(key)
            vals = dict(name=name, active=True, eligible_for_commission=True)
            if not employee:
                Employee.create(dict(vals, sync_uuid=key, company_id=company.id))
            else:
                vals = {k: v for k, v in vals.items() if employee[k] != v}
                if not vals:
                    continue
                employee.write(vals)
            self._log_salesperson('upsert', key, name)
            changes += 1
        # No longer eligible, archived or deleted on Central. Keep the employee,
        # because past sales still refer to them.
        for employee in Employee.search([('company_id', '=', company.id),
                                         ('eligible_for_commission', '=', True),
                                         ('sync_uuid', 'not in', list(wanted))]):
            employee.eligible_for_commission = False
            self._log_salesperson('not eligible', employee.sync_uuid, employee.name)
            changes += 1
        return changes

    @api.model
    def _log_salesperson(self, operation, key, name):
        version = self.env['ir.config_parameter'].sudo().get_param('central_to_till.last_version')
        self.env['till.sync.log']._log_received(dict(
            version=version or 0, model='hr.employee', operation=operation,
            sync_uuid=key, data=dict(name=name)))


class TillSyncLog(models.Model):
    _inherit = 'till.sync.log'

    @api.model
    def _build_summary(self, item):
        if item.get('model') == 'hr.employee':
            return f"Salesperson {item['operation']}: {item['data']['name']}"
        return super()._build_summary(item)


class PosConfig(models.Model):
    _inherit = 'pos.config'

    def _till_channels(self, details):
        channels = super()._till_channels(details)
        last = self.env['pos.sync.activity'].sudo().search(
            [('config_id', '=', self.id), ('channel', '=', CHANNEL)], limit=1)
        catalog = channels['catalog']
        if last and not last.successful and catalog['tone'] == 'success':
            catalog.update(label='Check failed', tone='danger', hint='Salespeople: ' + last.detail)
        return channels
