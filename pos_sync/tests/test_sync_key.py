import json
import os
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestSyncKey(TransactionCase):
    def setUp(self):
        super().setUp()
        self.admin = new_test_user(self.env, 'sync_admin', groups='base.group_system')
        self.cashier = new_test_user(self.env, 'sync_cashier', groups='point_of_sale.group_pos_user')
        self.register = self.env['pos.config'].create({'name': 'Sync key register'})
        self.linked = {str(self.cashier.id): dict(company=self.env.company.id, config=self.register.id)}

    def _make(self, user=None, by=None, role='central', devices=None):
        env = dict(POS_SYNC_ROLE=role, POS_SYNC_DEVICES=json.dumps(self.linked if devices is None else devices))
        with patch.dict(os.environ, env):
            return (self.cashier if user is None else user).with_user(by or self.admin).action_new_pos_sync_key()

    def test_key_belongs_to_cashier_and_never_expires(self):
        action = self._make()
        key = action['context']['default_key']
        self.assertEqual(self.env['res.users.apikeys']._check_credentials(scope='rpc', key=key), self.cashier.id)
        saved = self.env['res.users.apikeys'].search([('user_id', '=', self.cashier.id)])
        self.assertEqual(len(saved), 1)
        self.assertFalse(saved.expiration_date)
        self.assertIn('Sync key register', action['name'])

    def test_refused(self):
        with self.assertRaises(AccessError):
            self._make(by=self.cashier)
        for values in (dict(role='till'), dict(role='off'), dict(devices={}), dict(user=self.admin),
                       dict(user=self.cashier + self.admin), dict(user=self.env['res.users'])):
            with self.assertRaises(UserError):
                self._make(**values)
        self.assertFalse(self.env['res.users.apikeys'].search([('user_id', 'in', (self.cashier + self.admin).ids)]))

    def test_button_only_for_administrators(self):
        def names(user):
            found = self.env['ir.actions.actions'].with_user(user).get_bindings('res.users')
            return [a['name'] for a in found.get('action', [])]
        self.assertIn('New POS sync key', names(self.admin))
        self.assertNotIn('New POS sync key', names(self.cashier))
