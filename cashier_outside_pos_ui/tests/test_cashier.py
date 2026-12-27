import json

from odoo.exceptions import AccessDenied, AccessError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import mute_logger

LOG = 'odoo.addons.cashier_outside_pos_ui.models.ir_http'


@tagged('post_install', '-at_install')
class TestCashier(HttpCase):

    def setUp(self):
        super().setUp()
        self.cashier = new_test_user(
            self.env, login='cashier_test', groups='cashier_outside_pos_ui.group_pos_cashier')
        self.normal = new_test_user(
            self.env, login='posuser_test', groups='base.group_user,point_of_sale.group_pos_user')
        self.admin_user = new_test_user(
            self.env, login='admin_test', groups='base.group_user,base.group_erp_manager')

    def _login_browser(self, login, password):
        res = self._rpc('/web/session/authenticate', {
            'db': self.env.cr.dbname, 'login': login, 'password': password})
        self.assertNotIn('error', res)
        self.assertTrue(res.get('result', {}).get('uid'))

    def _rpc(self, url, params):
        response = self.url_open(
            url, data=json.dumps({'jsonrpc': '2.0', 'params': params}),
            headers={'Content-Type': 'application/json'})
        return response.json()

    def _call(self, model, method, args=None):
        return self._rpc('/web/dataset/call_kw', {
            'model': model, 'method': method, 'args': args or [], 'kwargs': {}})

    def test_menus(self):
        visible = self.env['ir.ui.menu'].with_user(self.cashier)._visible_menu_ids()
        self.assertEqual(set(visible), {
            self.env.ref('point_of_sale.menu_point_root').id,
            self.env.ref('point_of_sale.menu_pos_dashboard').id,
        })
        self.assertGreater(len(self.env['ir.ui.menu'].with_user(self.normal)._visible_menu_ids()), 2)

    def test_actions(self):
        self._login_browser('cashier_test', 'cashier_test')
        self.assertNotIn('error', self._rpc('/web/action/load', {'action_id': 'point-of-sale'}))
        with mute_logger(LOG, 'odoo.http'):
            for action in (
                'contacts',
                'discuss',
                'point_of_sale.action_pos_pos_form',
                'point_of_sale.product_product_action_edit_pos',
                'point_of_sale.action_pos_order_filtered',
            ):
                self.assertIn('error', self._rpc('/web/action/load', {'action_id': action}), action)

    def test_views_and_urls(self):
        self._login_browser('cashier_test', 'cashier_test')
        self.assertNotIn('error', self._call('pos.config', 'get_views', [[[False, 'kanban']]]))
        self.assertNotIn('error', self._call('res.partner', 'get_views', [[[False, 'form']]]))
        self.assertNotIn('error', self._call('res.users', 'search_read', [[], ['name']]))
        with mute_logger(LOG, 'odoo.http'):
            for model in ('pos.order', 'product.template', 'res.users', 'stock.picking'):
                self.assertIn('error', self._call(model, 'get_views', [[[False, 'list']]]), model)
            for model in ('pos.order', 'pos.payment', 'product.template', 'product.product'):
                self.assertIn('error', self._call(model, 'web_search_read', [[], {}]), model)
            self.assertEqual(self.url_open('/odoo/m-res.partner').status_code, 403)
            self.assertEqual(self.url_open('/my').status_code, 403)
            self.assertEqual(self.url_open('/json/pos.order').status_code, 403)
            self.assertEqual(self.url_open('/web/export/csv').status_code, 403)

    def test_pos_actions_allowed(self):
        self._login_browser('cashier_test', 'cashier_test')
        for action in (
            'point_of_sale.action_client_pos_menu',
            'point_of_sale.sale_details_report',
            'point_of_sale.res_partner_action_edit_pos',
            'account.account_invoices',
        ):
            self.assertNotIn('error', self._rpc('/web/action/load', {'action_id': action}), action)

    def test_password_change_restricted(self):
        with self.assertRaises(AccessError):
            self.cashier.with_user(self.cashier).write({'password': 'new_password_1'})
        with self.assertRaises(AccessError):
            self.cashier.with_user(self.cashier).change_password('cashier_test', 'new_password_1')
        # An administrator can still set the cashier's password.
        self.cashier.with_user(self.admin_user).write({'password': 'admin_set_password'})

    def test_external_rpc_login_denied(self):
        credential = {'login': 'cashier_test', 'password': 'cashier_test', 'type': 'password'}
        with self.assertRaises(AccessDenied):
            self.env['res.users'].with_user(self.cashier)._check_credentials(
                credential, {'interactive': False})
        res = self._rpc('/jsonrpc', {
            'service': 'common',
            'method': 'authenticate',
            'args': [self.env.cr.dbname, 'cashier_test', 'cashier_test', {}],
        })
        self.assertFalse(res.get('result'))

    def test_normal_user_unaffected(self):
        self.authenticate('posuser_test', 'posuser_test')
        self.assertNotIn('error', self._rpc('/web/action/load', {'action_id': 'contacts'}))

    def test_restrict_debug_mode_group(self):
        no_debug_user = new_test_user(
            self.env,
            login='nodebug_test',
            groups='base.group_user,cashier_outside_pos_ui.restrict_debug_mode',
        )
        admin_with_flag = new_test_user(
            self.env,
            login='admin_nodebug_test',
            groups='base.group_user,base.group_system,cashier_outside_pos_ui.restrict_debug_mode',
        )
        # Groups remain separate: cashier alone is not debug-restricted; restrict_debug_mode alone is not a cashier.
        self.assertFalse(self.cashier._is_debug_restricted())
        self.assertFalse(no_debug_user._is_pos_cashier())
        self.assertTrue(no_debug_user._is_debug_restricted())
        self.assertFalse(admin_with_flag._is_debug_restricted())

        # Restricted user: ?debug=1 and ?debug=assets are silently stripped and debug stays empty.
        self._login_browser('nodebug_test', 'nodebug_test')
        with mute_logger(LOG):
            for mode in ('1', 'assets', 'tests'):
                res = self.url_open(f'/odoo?debug={mode}')
                self.assertEqual(res.status_code, 200)
                self.assertNotIn('debug=', res.url)
                self.assertIn('debug: ""', res.text)
        # Restricted user (without cashier group) can still load other apps normally.
        self.assertNotIn('error', self._rpc('/web/action/load', {'action_id': 'contacts'}))

        # Unauthenticated ?debug=1 before login is also cleared after logging in as restricted user.
        self.opener.cookies.clear()
        self.url_open('/web/login?debug=1')
        self._login_browser('nodebug_test', 'nodebug_test')
        with mute_logger(LOG):
            res = self.url_open('/odoo')
            self.assertEqual(res.status_code, 200)
            self.assertIn('debug: ""', res.text)

        # Normal user without restrict_debug_mode CAN enter debug mode.
        self.opener.cookies.clear()
        self._login_browser('posuser_test', 'posuser_test')
        res = self.url_open('/odoo?debug=1')
        self.assertEqual(res.status_code, 200)
        self.assertIn('debug: "1"', res.text)

        # System administrator is exempt even if restrict_debug_mode is ticked.
        self.opener.cookies.clear()
        self._login_browser('admin_nodebug_test', 'admin_nodebug_test')
        res = self.url_open('/odoo?debug=1')
        self.assertEqual(res.status_code, 200)
        self.assertIn('debug: "1"', res.text)
