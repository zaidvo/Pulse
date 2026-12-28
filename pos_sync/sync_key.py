"""New sync key for a till, made by an administrator on the central server.

Cashiers cannot open their profile, where Odoo normally makes API keys. This uses
Odoo's own key generator, so the key is stored hashed and is shown only once.
"""
import json
import os

from odoo import fields, models
from odoo.exceptions import AccessError, UserError

from .bridge import role


class Users(models.Model):
    _inherit = 'res.users'

    def action_new_pos_sync_key(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError('Only an administrator can make a sync key.')
        if len(self) != 1:
            raise UserError('Select one cashier only.')
        if role() != 'central':
            raise UserError('Sync keys are made on the central server, not on this PC.')
        if self.has_group('base.group_system'):
            raise UserError('Choose a cashier, not an administrator.')
        device = json.loads(os.environ.get('POS_SYNC_DEVICES') or '{}').get(str(self.id))
        if not self.active or not device:
            raise UserError(f'{self.name} is not linked to a register for sync (POS_SYNC_DEVICES), '
                            'so a key would not work.')
        register = self.env['pos.config'].sudo().browse(device['config']).exists()
        # sudo: only an administrator may make a key without an expiry date. A key that
        # expires would stop the till's sync on that day.
        key = self.env['res.users.apikeys'].with_user(self).sudo()._generate(
            None, f'POS Sync {fields.Date.today():%d %b %Y}', None)
        return {
            'type': 'ir.actions.act_window',
            'name': f'Sync key: {self.name} - {register.name or "unknown register"}',
            'res_model': 'res.users.apikeys.show',
            'views': [(False, 'form')],
            'target': 'new',
            'context': {'default_key': key},
        }
