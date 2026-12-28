import json
import os
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestSyncKey(TransactionCase):
    def setUp(self):
        super().setUp()
        self.admin = new_test_user(self.env, 'sync_admin', groups='base.group_system')
        self.cashier = new_test_user(self.env, 'sync_cashier', groups='point_of_sale.group_pos_user')
        self.register = self.env['pos.config'].create({'name': 'Sync key register'})
        self.linked = {str(self.cashier.id): dict(company=self.env.company.id, config=self.register.id)}

    def _server(self, role='central', devices=None):
        return patch.dict(os.environ, POS_SYNC_ROLE=role,
                          POS_SYNC_DEVICES=json.dumps(self.linked if devices is None else devices))

    def _keys(self, users=None):
        return self.env['res.users.apikeys'].search([('user_id', 'in', (users or self.cashier).ids)])

    def _window(self, duration=None):
        action = self.cashier.with_user(self.admin).action_new_pos_sync_key()
        form = Form(self.env[action['res_model']].with_user(self.admin).with_context(**action['context']))
        self.assertEqual(form.register, 'Sync key register')
        if duration:
            form.duration = duration
        return form

    def test_key_belongs_to_cashier_and_never_expires_by_default(self):
        with self._server():
            form = self._window()
            self.assertEqual(form.duration, '0')
            self.assertFalse(form.expiration_text)
            wizard = form.save()
            self.assertFalse(self._keys(), 'Opening the window must not make a key')
            action = wizard.create_key()
        key = action['context']['default_key']
        self.assertEqual(self.env['res.users.apikeys']._check_credentials(scope='rpc', key=key), self.cashier.id)
        self.assertEqual(len(self._keys()), 1)
        self.assertFalse(self._keys().expiration_date)
        self.assertIn('Sync key register', action['name'])

    def test_chosen_expiry(self):
        for days in (7, 30, 90):
            with self._server():
                form = self._window(str(days))
                expected = fields.Date.today() + timedelta(days=days)
                self.assertEqual(form.expiration_text, f'{expected.day} {expected:%B %Y}')
                form.save().create_key()
            saved = self._keys()
            self.assertEqual(saved.expiration_date.date(), expected)
            saved._remove()

    def test_refused(self):
        def make(user=None, by=None, **server):
            with self._server(**server):
                (self.cashier if user is None else user).with_user(by or self.admin).action_new_pos_sync_key()
        with self.assertRaises(AccessError):
            make(by=self.cashier)
        for values in (dict(role='till'), dict(role='off'), dict(devices={}), dict(user=self.admin),
                       dict(user=self.cashier + self.admin), dict(user=self.env['res.users'])):
            with self.assertRaises(UserError):
                make(**values)

    def test_window_checks_again(self):
        Window = self.env['pos.sync.key']
        with self._server():
            with self.assertRaises(AccessError):
                Window.with_user(self.cashier).create({'user_id': self.cashier.id})
            for user in (self.admin, self.env.ref('base.user_admin')):
                with self.assertRaises(UserError):
                    Window.with_user(self.admin).create({'user_id': user.id}).create_key()
            wizard = Window.with_user(self.admin).create({'user_id': self.cashier.id})
        with self._server(role='till'), self.assertRaises(UserError):
            wizard.create_key()
        self.assertFalse(self._keys(self.cashier + self.admin))

    def test_leaving_the_key_window_saves_nothing(self):
        Show = self.env['res.users.apikeys.show'].with_user(self.admin)
        with self.assertNoLogs('odoo.sql_db', 'ERROR'):
            self.assertEqual(Show.web_save({'key': 'not-a-real-key'}, {}), [{'id': False}])

    def test_button_only_for_administrators(self):
        def names(user):
            found = self.env['ir.actions.actions'].with_user(user).get_bindings('res.users')
            return [a['name'] for a in found.get('action', [])]
        self.assertIn('New POS sync key', names(self.admin))
        self.assertNotIn('New POS sync key', names(self.cashier))
