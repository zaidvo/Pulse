import json
import os
from unittest.mock import Mock, mock_open, patch
from uuid import uuid4

import requests

from odoo.tests import tagged
from odoo.addons.point_of_sale.tests.common import TestPoSCommon
from odoo.addons.pos_sync.protocol import encode, validate

from ..models.hr_employee import initialize_employees

OPEN = 'odoo.addons.salesperson_sync.models.central_sync_change.open'


@tagged('post_install', '-at_install')
class TestSalespersonSync(TestPoSCommon):

    def setUp(self):
        super().setUp()
        self.config = self.basic_config
        self.open_new_session()
        self.company = self.config.company_id
        self.Employee = self.env['hr.employee'].with_context(active_test=False)
        self.Employee.search([]).eligible_for_commission = False
        self.changes = self.env['central.sync.change'].sudo()
        self.queue = self.env['pos.sync.stage'].sudo()
        self.product = self.env['product.product'].create(dict(
            name='Shirt', default_code='SP-SHIRT', available_in_pos=True,
            taxes_id=[(5, 0, 0)], list_price=150))
        self.device = dict(code='TEST', company=self.company.id, config=self.config.id)

    def till(self):
        return patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id),
                          POS_SYNC_URL='https://central.invalid')

    def employee(self, name, eligible=True, **vals):
        return self.Employee.create(dict(
            name=name, company_id=self.company.id, eligible_for_commission=eligible, **vals))

    def pull(self, people, status=200):
        with self.till(), patch(OPEN, mock_open(read_data='key'), create=True), patch('requests.get') as get:
            if isinstance(people, Exception):
                get.side_effect = people
            get.return_value = Mock(status_code=status, json=lambda: dict(salespeople=people))
            return self.changes._pull_salespeople()

    def checkout(self, salesperson=None):
        """Complete a sale through the call the POS screen makes, on a till."""
        data = self.create_ui_order_data([(self.product, 1)], payments=[(self.cash_pm1, 150)])
        data['uuid'] = str(uuid4())
        if salesperson is not None:
            data['salesperson_id'] = salesperson
        with self.till():
            self.env['pos.order'].sync_from_ui([data])
        order = self.env['pos.order'].search([('uuid', '=', data['uuid'])])
        return order, self.queue.search([('sale', '=', order.uuid)])

    def receive(self, payload):
        """Post a till's payload on central as another, new sale."""
        payload = dict(payload, event=str(uuid4()), order=str(uuid4()))
        result = self.queue._receive(self.device, payload, validate(payload))
        self.assertEqual(result['status'], 'posted', result)
        return self.env['pos.order'].browse(result['order_id']), payload

    def test_central_sends_only_eligible_active_people_of_the_company(self):
        good = self.employee('Alice', pin='1234')
        self.employee('Bob', eligible=False)
        self.employee('Gone', active=False)
        other = self.env['res.company'].create({'name': 'Other shop'})
        self.Employee.create(dict(name='Other', company_id=other.id, eligible_for_commission=True))
        self.assertEqual(self.Employee._sync_salespeople(self.company.id),
                         [dict(sync_uuid=good.sync_uuid, name='Alice')])

    def test_till_follows_central(self):
        local = self.employee('Local only')
        a, b = str(uuid4()), str(uuid4())
        self.assertEqual(self.pull([dict(sync_uuid=a, name='Ali'), dict(sync_uuid=b, name='Ali')]), 3)
        first, second = (self.Employee.search([('sync_uuid', '=', k)]) for k in (a, b))
        self.assertTrue(first.eligible_for_commission and second.eligible_for_commission)
        self.assertNotEqual(first, second, 'Two people may share a name')
        self.assertEqual(first.company_id, self.company)
        self.assertFalse(local.eligible_for_commission)
        # Nothing to do the next minute.
        logs = self.env['till.sync.log'].search_count([])
        self.assertEqual(self.pull([dict(sync_uuid=a, name='Ali'), dict(sync_uuid=b, name='Ali')]), 0)
        self.assertEqual(self.env['till.sync.log'].search_count([]), logs)
        # Rename one, switch the other off.
        self.assertEqual(self.pull([dict(sync_uuid=a, name='Ali Khan')]), 2)
        self.assertEqual(first.name, 'Ali Khan')
        self.assertFalse(second.eligible_for_commission)
        self.assertTrue(second.active)
        # Back on, even after it was archived on the till.
        second.active = False
        self.assertEqual(self.pull([dict(sync_uuid=a, name='Ali Khan'), dict(sync_uuid=b, name='Ali')]), 1)
        self.assertTrue(second.active and second.eligible_for_commission)
        self.assertEqual(self.pull([]), 2)

    def test_open_pos_is_told_only_about_changes(self):
        person = [dict(sync_uuid=str(uuid4()), name='Sara')]
        with patch.object(type(self.env['pos.config']), '_notify_till_catalog') as notify:
            self.pull(person)
            self.pull(person)
        self.assertEqual(notify.call_count, 1)

    def test_failed_download_changes_nothing(self):
        sara = self.employee('Sara')
        good = dict(sync_uuid=str(uuid4()), name='New')
        for people, status, hint in (
                ([], 401, 'API key'), ([], 404, 'addon upgrade'), ([], 500, 'unavailable'),
                (requests.ConnectionError(), 200, 'connection'), (None, 200, 'connection'),
                ([good, dict(sync_uuid='bad', name='X')], 200, ''),
                ([good, dict(sync_uuid=str(uuid4()), name=' ')], 200, '')):
            with self.subTest(status=status, people=people), self.assertLogs(level='WARNING'):
                self.assertEqual(self.pull(people, status), 0)
                last = self.env['pos.sync.activity'].sudo().search([('channel', '=', 'Salespeople')], limit=1)
                self.assertFalse(last.successful)
                self.assertIn(hint, last.detail)
                self.assertTrue(sara.eligible_for_commission)
                self.assertFalse(self.Employee.search([('sync_uuid', '=', good['sync_uuid'])]))

    def test_existing_employees_get_the_same_uuid_in_each_copy(self):
        people = self.employee('One') | self.employee('Two')
        def run():
            self.env.cr.execute('UPDATE hr_employee SET sync_uuid = NULL WHERE id IN %s', [people._ids])
            initialize_employees(self.env.cr)
            people.invalidate_recordset(['sync_uuid'])
            return people.mapped('sync_uuid')
        first = run()
        self.assertEqual(len(set(first)), 2)
        self.assertEqual(run(), first)

    def test_sale_carries_its_salesperson_to_central(self):
        sara = self.employee('Sara')
        order, row = self.checkout(sara.id)
        self.assertEqual(order.salesperson_id, sara)
        payload = json.loads(row.payload)
        self.assertEqual(row.state, 'pending')
        self.assertEqual(payload['salesperson'], dict(sync_uuid=sara.sync_uuid, name='Sara'))
        # Eligibility removed, renamed and archived before the upload.
        sara.write(dict(eligible_for_commission=False, name='Sara K', active=False))
        central, sent = self.receive(payload)
        self.assertEqual(central.salesperson_id, sara)
        self.assertFalse(central.general_note)
        self.assertEqual(self.queue._receive(self.device, sent, encode(sent)),
                         dict(status='duplicate', order_id=central.id))

    def test_salesperson_is_optional(self):
        for value in (None, False):
            order, row = self.checkout(value)
            payload = json.loads(row.payload)
            self.assertEqual(row.state, 'pending')
            self.assertNotIn('salesperson', payload)
            central, _sent = self.receive(payload)
            self.assertFalse(central.salesperson_id)
            self.assertFalse(central.general_note)

    def test_deleted_salesperson_never_holds_the_sale(self):
        sara = self.employee('Sara')
        payload = json.loads(self.checkout(sara.id)[1].payload)
        payload['salesperson']['sync_uuid'] = str(uuid4())
        with self.assertLogs(level='WARNING'):
            central, _sent = self.receive(payload)
        self.assertEqual(central.state, 'paid')
        self.assertFalse(central.salesperson_id)
        self.assertIn('Sara', central.general_note)

    def test_other_company_salesperson_not_used(self):
        other = self.env['res.company'].create({'name': 'Other shop'})
        stranger = self.Employee.create(dict(name='Other', company_id=other.id))
        payload = json.loads(self.checkout(self.employee('Sara').id)[1].payload)
        payload['salesperson'] = dict(sync_uuid=stranger.sync_uuid, name='Other')
        with self.assertLogs(level='WARNING'):
            self.assertFalse(self.receive(payload)[0].salesperson_id)

    def test_invalid_salesperson_payload(self):
        payload = json.loads(self.checkout(self.employee('Sara').id)[1].payload)
        key = str(uuid4())
        for bad in (None, 'Sara', {}, dict(sync_uuid=key), dict(sync_uuid='x', name='S'),
                    dict(sync_uuid=5, name='S'), dict(sync_uuid=key, name='S' * 257),
                    dict(sync_uuid=key, name='S', pin='1')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate(dict(payload, salesperson=bad))

    def test_sale_waits_until_central_is_upgraded(self):
        self.queue.search([('state', 'in', ('pending', 'review'))]).state = 'sent'
        _order, row = self.checkout(self.employee('Sara').id)
        ready = dict(protocol=3, exact_copy=True, exact_sale=True, negative_opening=True, original_dates=True,
                     pos_reference=True, session_open=True, sale_taxes=True, transaction_times=True,
                     cash_rounding=True, global_discount=True, manual_refunds=True)
        def reply(**data):
            return Mock(status_code=200, json=lambda: data)
        with self.till(), patch('builtins.open', mock_open(read_data='key')), patch(
                'requests.request', side_effect=[
                    reply(**ready), reply(**ready, salesperson=True),
                    reply(event=row.event, status='posted', order_id=7)]) as send:
            self.assertEqual(self.queue._run_once(), 0)
            self.assertEqual(row.state, 'pending')
            self.assertIn('Salesperson Sync', row.message)
            self.assertEqual(self.queue._run_once(), 1)
        self.assertEqual((row.state, row.remote_order_id), ('sent', 7))
        self.assertEqual(send.call_args.kwargs['json']['salesperson']['name'], 'Sara')
        self.assertTrue(self.queue._sync_features()['salesperson'])
