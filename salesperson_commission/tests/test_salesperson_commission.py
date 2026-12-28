from uuid import uuid4

from odoo import Command, fields
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestSalespersonCommission(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company

        cls.emp_eligible_1 = cls.env['hr.employee'].create({
            'name': 'Alice Commission',
            'company_id': cls.company.id,
            'eligible_for_commission': True,
        })
        cls.emp_eligible_2 = cls.env['hr.employee'].create({
            'name': 'Bob Commission',
            'company_id': cls.company.id,
            'eligible_for_commission': True,
        })
        cls.emp_ineligible = cls.env['hr.employee'].create({
            'name': 'Charlie NoCommission',
            'company_id': cls.company.id,
            'eligible_for_commission': False,
        })

        cls.pos_manager = new_test_user(
            cls.env,
            login='salesperson_test_pos_manager',
            groups='base.group_user,point_of_sale.group_pos_manager,hr.group_hr_user',
            name='POS Manager User',
        )
        cls.pos_user = new_test_user(
            cls.env,
            login='salesperson_test_pos_user',
            groups='base.group_user,point_of_sale.group_pos_user',
            name='POS Cashier User',
        )

        cls.pos_config = cls.env['pos.config'].search([('company_id', '=', cls.company.id)], limit=1)
        if not cls.pos_config:
            cls.pos_config = cls.env['pos.config'].create({
                'name': 'Test POS Salesperson',
                'company_id': cls.company.id,
            })

        cls.product = cls.env['product.product'].create({
            'name': 'Commission Test Product',
            'available_in_pos': True,
            'list_price': 25.0,
            'type': 'consu',
        })

    def _open_test_session(self, module_pos_hr=False):
        self.pos_config.write({'module_pos_hr': module_pos_hr})
        open_sessions = self.env['pos.session'].search([
            ('config_id', '=', self.pos_config.id),
            ('state', '!=', 'closed'),
        ])
        if open_sessions:
            return open_sessions[0]
        return self.env['pos.session'].create({
            'user_id': self.pos_manager.id,
            'config_id': self.pos_config.id,
        })

    def _make_order_payload(self, session, salesperson_id=False):
        return {
            'amount_paid': 0.0,
            'amount_return': 0.0,
            'amount_tax': 0.0,
            'amount_total': 25.0,
            'company_id': self.company.id,
            'config_id': session.config_id.id,
            'date_order': fields.Datetime.to_string(fields.Datetime.now()),
            'lines': [
                [0, 0, {
                    'full_product_name': self.product.display_name,
                    'price_subtotal': 25.0,
                    'price_subtotal_incl': 25.0,
                    'price_unit': 25.0,
                    'product_id': self.product.id,
                    'qty': 1.0,
                    'tax_ids': [],
                    'uuid': str(uuid4()),
                }],
            ],
            'name': f'Order {uuid4().hex[:8]}',
            'partner_id': False,
            'payment_ids': [],
            'salesperson_id': salesperson_id,
            'sequence_number': 1,
            'session_id': session.id,
            'state': 'draft',
            'user_id': self.pos_manager.id,
            'uuid': str(uuid4()),
        }

    def test_01_employee_field_and_view(self):
        default_emp = self.env['hr.employee'].create({'name': 'Default Emp'})
        self.assertFalse(default_emp.eligible_for_commission)

        public_eligible = self.env['hr.employee.public'].browse(self.emp_eligible_1.id)
        public_ineligible = self.env['hr.employee.public'].browse(self.emp_ineligible.id)
        self.assertTrue(public_eligible.eligible_for_commission)
        self.assertFalse(public_ineligible.eligible_for_commission)

        form_view = self.env['hr.employee'].get_view(
            self.env.ref('hr.view_employee_form').id, 'form'
        )
        self.assertIn('eligible_for_commission', form_view['arch'])

    def test_02_pos_load_data_without_pos_hr_as_manager_and_cashier(self):
        session = self._open_test_session(module_pos_hr=False)
        for user in (self.pos_manager, self.pos_user):
            data = session.with_user(user).load_data([])
            self.assertIn('hr.employee.public', data)
            self.assertNotIn('error', data['hr.employee.public'])
            self.assertIn('eligible_for_commission', data['hr.employee.public']['fields'])

            loaded_ids = {rec['id'] for rec in data['hr.employee.public']['data']}
            self.assertIn(self.emp_eligible_1.id, loaded_ids)
            self.assertIn(self.emp_eligible_2.id, loaded_ids)
            self.assertNotIn(self.emp_ineligible.id, loaded_ids)

            self.assertIn('salesperson_id', data['pos.order']['relations'])
            self.assertEqual(
                data['pos.order']['relations']['salesperson_id']['relation'],
                'hr.employee.public',
            )

    def test_03_pos_load_data_with_pos_hr_and_restricted_cashiers(self):
        # Restrict pos_hr cashiers to ONLY emp_ineligible, while emp_eligible_1/2
        # are non-cashier floor salespeople: salespeople must still load for the
        # Salesperson button without leaking into pos_hr's hr.employee cashier list!
        self.pos_config.write({
            'module_pos_hr': True,
            'basic_employee_ids': [Command.set([self.emp_ineligible.id])],
        })
        session = self._open_test_session(module_pos_hr=True)
        data = session.with_user(self.pos_manager).load_data([])

        salespeople_ids = {rec['id'] for rec in data['hr.employee.public']['data']}
        self.assertIn(self.emp_eligible_1.id, salespeople_ids)
        self.assertIn(self.emp_eligible_2.id, salespeople_ids)
        self.assertNotIn(self.emp_ineligible.id, salespeople_ids)

        cashier_ids = {rec['id'] for rec in data['hr.employee']['data']}
        self.assertIn(self.emp_ineligible.id, cashier_ids)
        self.assertNotIn(self.emp_eligible_1.id, cashier_ids)
        self.assertNotIn(self.emp_eligible_2.id, cashier_ids)

    def test_04_sync_from_ui_saves_optional_salesperson_and_group_by(self):
        session = self._open_test_session(module_pos_hr=False)

        payload_with_sp = self._make_order_payload(session, salesperson_id=self.emp_eligible_1.id)
        payload_without_sp = self._make_order_payload(session, salesperson_id=False)

        result = self.env['pos.order'].sync_from_ui([payload_with_sp, payload_without_sp])
        synced_orders = self.env['pos.order'].browse([o['id'] for o in result['pos.order']])

        order_with = synced_orders.filtered(lambda o: o.uuid == payload_with_sp['uuid'])
        order_without = synced_orders.filtered(lambda o: o.uuid == payload_without_sp['uuid'])

        self.assertEqual(order_with.salesperson_id, self.emp_eligible_1)
        self.assertFalse(order_without.salesperson_id)

        # New order / copied order must not inherit salesperson_id
        copied = order_with.copy()
        self.assertFalse(copied.salesperson_id)

        # Group-by salesperson works via read_group for both manager and non-HR POS user
        domain = [('id', 'in', (order_with | order_without).ids)]
        for user in (self.pos_manager, self.pos_user):
            groups = self.env['pos.order'].with_user(user).read_group(
                domain, ['salesperson_id'], ['salesperson_id']
            )
            group_keys = {g['salesperson_id'][0] if g['salesperson_id'] else False for g in groups}
            self.assertEqual(group_keys, {self.emp_eligible_1.id, False})

    def test_05_pos_order_backend_views(self):
        form_view = self.env['pos.order'].get_view(
            self.env.ref('point_of_sale.view_pos_pos_form').id, 'form'
        )
        list_view = self.env['pos.order'].get_view(
            self.env.ref('point_of_sale.view_pos_order_tree').id, 'list'
        )
        search_view = self.env['pos.order'].get_view(
            self.env.ref('point_of_sale.view_pos_order_filter').id, 'search'
        )

        self.assertIn('salesperson_id', form_view['arch'])
        self.assertIn('salesperson_id', list_view['arch'])
        self.assertIn('salesperson_id', search_view['arch'])
        self.assertIn('group_by_salesperson', search_view['arch'])
