"""New sync key for a till, made by an administrator on the central server.

Cashiers cannot open their profile, where Odoo normally makes API keys. This uses
Odoo's own key generator, so the key is stored hashed and is shown only once.
"""
import json
import os
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .bridge import role


class Users(models.Model):
    _inherit = 'res.users'

    def _pos_sync_key_register(self):
        """The register this cashier syncs, or an error saying why no key can be made."""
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
        return self.env['pos.config'].sudo().browse(device['config']).exists()

    def action_new_pos_sync_key(self):
        self._pos_sync_key_register()
        return {
            'type': 'ir.actions.act_window',
            'name': 'New POS sync key',
            'res_model': 'pos.sync.key',
            'views': [(False, 'form')],
            'target': 'new',
            'context': {'default_user_id': self.id, 'dialog_size': 'medium'},
        }


class ShowKey(models.AbstractModel):
    _inherit = 'res.users.apikeys.show'

    def web_save(self, vals, specification, next_id=None):
        # The browser saves an open form when its page is left. This one has no table,
        # so the save failed and the error wrote the whole key to the server log.
        return [{'id': False}]


class SyncKey(models.TransientModel):
    _name = 'pos.sync.key'
    _description = 'New POS sync key'

    user_id = fields.Many2one('res.users', 'Cashier', required=True, readonly=True, ondelete='cascade')
    register = fields.Char(compute='_compute_register')
    # A key that expires stops the till's sync on that day, so shops use the default.
    duration = fields.Selection(
        [('0', 'No expiry'), ('7', '1 week'), ('30', '1 month'), ('90', '3 months')],
        'Expires', required=True, default='0')
    expiration_date = fields.Date(compute='_compute_expiration_date')
    # Written out: 02/03/2027 can be read as two different days.
    expiration_text = fields.Char(compute='_compute_expiration_date')

    @api.depends('user_id')
    def _compute_register(self):
        for wizard in self:
            wizard.register = wizard.user_id._pos_sync_key_register().name or 'Unknown register'

    @api.depends('duration')
    def _compute_expiration_date(self):
        for wizard in self:
            days = int(wizard.duration or 0)
            date = fields.Date.today() + timedelta(days=days) if days else False
            wizard.expiration_date = date
            wizard.expiration_text = f'{date.day} {date:%B %Y}' if date else False

    def create_key(self):
        self.ensure_one()
        user = self.user_id
        register = user._pos_sync_key_register()
        # sudo: only an administrator may make a key without an expiry date.
        key = self.env['res.users.apikeys'].with_user(user).sudo()._generate(
            None, f'POS Sync {fields.Date.today():%d %b %Y}', self.expiration_date)
        return {
            'type': 'ir.actions.act_window',
            'name': f'Sync key: {user.name} - {register.name or "unknown register"}',
            'res_model': 'res.users.apikeys.show',
            'views': [(self.env.ref('pos_sync.view_sync_key_show').id, 'form')],
            'target': 'new',
            'context': {'default_key': key, 'dialog_size': 'medium'},
        }
