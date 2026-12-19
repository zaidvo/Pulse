import json
import os
from unittest.mock import patch, mock_open, Mock
from uuid import uuid4
import requests

from odoo.tests import tagged
from odoo.addons.point_of_sale.tests.common import TestPoSCommon

from ..protocol import encode, validate
from ..cash import cash_signature, movement_id, receive_cash, validate_cash
from ..posting import match_payment, InvalidSale
from ..closing import capture_close, receive_close, validate_close, upload_close
from odoo.exceptions import UserError


@tagged('post_install', '-at_install')
class TestPosting(TestPoSCommon):
    def setUp(self):
        super().setUp()
        self.config = self.basic_config
        self.open_new_session()
        self.tea = self.env['product.product'].create(dict(
            name='Test tea', default_code='PILOT-TEA', available_in_pos=True,
            is_storable=True, taxes_id=[(5, 0, 0)], list_price=150,
        ))
        self.queue = self.env['pos.sync.stage'].sudo()
        self.device = dict(code='TEST', company=self.config.company_id.id,
                           config=self.config.id, skus=['PILOT-TEA'])
        self.sale = dict(
            v=1, event=str(uuid4()), order=str(uuid4()), shift=str(uuid4()),
            currency=self.currency.name, total=150, rounding=0,
            sold_utc='2026-01-01 12:00:00',
            lines=[dict(key='PILOT-TEA', qty=1, unit=150, discount=0, amount=150)],
            payments=[dict(key=self.cash_pm1.name, amount=150)],
        )

    def receive(self):
        return self.queue._receive(self.device, self.sale, encode(self.sale))

    def opening(self):
        return dict(v=1, event=self.sale['shift'], shift=self.sale['shift'],
                    notes='Drawer 1', cash=50, currency=self.currency.name, cash_control=True)

    def close_empty(self):
        self.pos_session.post_closing_cash_details(0)
        self.pos_session.update_closing_control_state_session('test')
        self.assertTrue(self.pos_session.close_session_from_ui()['successful'])

    def test_open_before_sales_and_replay(self):
        data = self.opening()
        self.assertEqual(self.queue._receive_opening(self.device, data)['status'], 'retry')
        self.assertFalse(self.pos_session.sync_source_shift)
        self.close_empty()
        bad = dict(data, currency='EUR' if self.currency.name != 'EUR' else 'USD')
        self.assertEqual(self.queue._receive_opening(self.device, bad)['status'], 'review')
        self.assertFalse(self.config.current_session_id)
        result = self.queue._receive_opening(self.device, data)
        self.assertEqual(result['status'], 'opened', result)
        session = self.config.current_session_id
        self.assertEqual(session.id, result['session_id'])
        self.assertEqual(session.cash_register_balance_start, 50)
        self.assertEqual(session.opening_notes, 'Drawer 1')
        self.assertEqual(session.sync_source_shift, self.sale['shift'])
        self.assertEqual(self.queue._receive_opening(self.device, data),
                         dict(status='duplicate', session_id=session.id))
        self.assertEqual(self.queue._receive_opening(self.device, dict(data, cash=40))['status'], 'conflict')
        self.assertEqual(self.receive()['status'], 'posted')
        self.assertEqual(session.order_ids.amount_total, 150)
        self.assertEqual(session.cash_register_balance_end, 200)

    def test_offline_opening_and_order_sequence(self):
        self.close_empty()
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id),
                        POS_SYNC_URL='https://test.invalid'):
            session = self.open_new_session(50)
            session.set_opening_control(99, 'ignored')
            row = self.queue.search([('event', '=', session.pilot_shift)])
            self.assertEqual(row.state, 'pending')
            self.assertEqual(json.loads(row.payload)['cash'], 50)
            self.sale['shift'] = session.pilot_shift
            sale = self.queue.create(dict(origin=row.origin, sale=self.sale['order'],
                                          event=self.sale['event'], payload=encode(self.sale), state='pending'))
            def reply(**data):
                return Mock(status_code=200, json=lambda: data)
            responses = [
                requests.ConnectionError(), reply(protocol=3, session_open=True),
                reply(event=row.event, status='retry'), reply(protocol=3, session_open=True),
                reply(event=row.event, status='duplicate', session_id=42),
                reply(event=sale.event, status='posted', order_id=123),
            ]
            with patch('builtins.open', mock_open(read_data='test')), patch(
                    'requests.request', side_effect=responses) as send:
                self.assertEqual(self.queue._run_once(), 0)
                self.assertEqual(self.queue._run_once(), 0)
                self.assertEqual(sale.state, 'pending')
                self.assertEqual(self.queue._run_once(), 1)
                self.assertEqual([call.args[1].split('/')[-1] for call in send.call_args_list],
                                 ['bootstrap', 'bootstrap', 'open', 'bootstrap', 'open', 'push'])
            self.assertEqual(row.remote_session_id, 42)
            self.assertEqual(sale.remote_order_id, 123)

    def make_close(self):
        self.close_empty()
        result = self.queue._receive_opening(self.device, self.opening())
        self.assertEqual(result['status'], 'opened')
        self.assertEqual(self.receive()['status'], 'posted')
        session = self.config.current_session_id
        data = json.loads(capture_close(session, {}, False)['payload'])
        data.update(shift=session.sync_source_shift, counted=200, notes='Count confirmed')
        return session, data

    def send_close(self, data):
        return receive_close(self.queue, self.device, data, validate_close(data))

    def test_close_reconciliation_replay_and_next_shift(self):
        session, data = self.make_close()
        for changed in (dict(expected=199), dict(orders=0), dict(signature='0'*64),
                        dict(payments=[dict(data['payments'][0], amount=149)])):
            self.assertEqual(self.send_close(dict(data, **changed))['status'], 'review')
            self.assertEqual(session.state, 'opened')
        self.assertEqual(self.send_close(dict(data, shift=str(uuid4())))['status'], 'conflict')
        result = self.send_close(data)
        self.assertEqual(result['status'], 'closed', result)
        self.assertEqual(session.closing_notes, 'Count confirmed')
        self.assertEqual(session.cash_register_balance_end_real, 200)
        self.assertEqual(session.cash_register_difference, 0)
        self.assertEqual(session.move_id.state, 'posted')
        self.assertEqual(sum(session.move_id.line_ids.mapped('balance')), 0)
        self.sale['shift'] = str(uuid4())
        self.assertEqual(self.queue._receive_opening(self.device, self.opening())['status'], 'opened')
        self.assertEqual(self.send_close(data), dict(status='duplicate', session_id=session.id))
        self.assertEqual(self.send_close(dict(data, counted=199))['status'], 'conflict')
        self.assertEqual(self.config.current_session_id.state, 'opened')

    def test_close_failure_rolls_back_and_count_difference(self):
        session, data = self.make_close()
        data['counted'] = 198
        with patch.object(type(session), 'close_session_from_ui', return_value={'successful': False}):
            self.assertEqual(self.send_close(data)['status'], 'review')
        self.assertEqual(session.state, 'opened')
        self.assertFalse(session.closing_notes)
        self.assertFalse(self.queue.search([('event', '=', data['event'])]))
        self.assertEqual(self.send_close(data)['status'], 'closed')
        self.assertEqual(session.cash_register_difference, -2)

    def test_cash_replay_and_reconciliation(self):
        session, data = self.make_close()
        shift = data['shift']
        obj = dict(v=1, event=movement_id(shift, 1), shift=shift, source_line=1,
                   currency=self.currency.name, direction='in', amount=10,
                   reason='Change', moved_at='2026-01-01 12:01:00')

        def deliver(movement):
            return receive_cash(self.queue, self.device, movement, validate_cash(movement))

        for invalid in (dict(amount=0), dict(amount=-5), dict(direction='other'), dict(event=str(uuid4()))):
            with self.assertRaises(ValueError):
                deliver(dict(obj, **invalid))
        self.assertEqual(deliver(dict(obj, currency='ZZZ'))['status'], 'review')
        first = deliver(obj)
        self.assertEqual(first['status'], 'posted', first)
        self.assertEqual(deliver(obj), dict(first, status='duplicate'))
        self.assertEqual(deliver(dict(obj, amount=20))['status'], 'conflict')
        out = dict(obj, direction='out', reason='Deposit', source_line=2, event=movement_id(shift, 2))
        self.assertEqual(deliver(out)['status'], 'posted')
        self.assertEqual(sorted(session.statement_line_ids.mapped('amount')), [-10, 10])
        # Net zero still requires matching individual receipts.
        self.assertEqual(self.send_close(data)['status'], 'review')
        self.assertEqual(deliver(dict(out, source_line=3, event=movement_id(shift, 3)))['status'], 'posted')
        rows = self.queue.search([('kind', '=', 'cash'), ('session_id', '=', session.id)])
        data.update(expected=190, counted=190, cash_signature=cash_signature(rows))
        result = self.send_close(data)
        self.assertEqual(result['status'], 'closed', result)
        self.assertEqual(session.cash_register_difference, 0)
        self.assertEqual(session.move_id.state, 'posted')
        self.assertEqual(deliver(obj), dict(first, status='duplicate'))
        self.assertEqual(deliver(dict(obj, source_line=4, event=movement_id(shift, 4)))['status'], 'review')

    def test_cash_only_shift_and_wrong_counter(self):
        self.close_empty()
        self.queue._receive_opening(self.device, self.opening())
        session = self.config.current_session_id
        shift = self.sale['shift']
        obj = dict(v=1, event=movement_id(shift, 9), shift=shift, source_line=9,
                   currency=self.currency.name, direction='out', amount=7.25,
                   reason='Petty cash', moved_at='2026-01-01 12:01:00')
        payload = validate_cash(obj)
        wrong = dict(self.device, code='OTHER')
        self.assertEqual(receive_cash(self.queue, wrong, obj, payload)['status'], 'conflict')
        self.assertFalse(session.statement_line_ids)
        data = json.loads(capture_close(session, {}, False)['payload'])
        result = receive_cash(self.queue, self.device, obj, payload)
        self.assertEqual(result['status'], 'posted')
        rows = self.queue.search([('event', '=', obj['event'])])
        data.update(shift=shift, expected=42.75, counted=42.75, cash_signature=cash_signature(rows))
        result = self.send_close(data)
        self.assertEqual(result['status'], 'closed', result)
        self.assertEqual(session.cash_register_difference, 0)
        self.assertEqual(rows.cash_line_id.move_id.state, 'posted')

    def test_cash_offline_queue(self):
        self.close_empty()
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id),
                        POS_SYNC_URL='https://test.invalid'):
            session = self.open_new_session(50)
            session.try_cash_in_out('in', 20, 'Float', {'translatedType': 'in'})
            session.try_cash_in_out('out', 5, 'Taxi', {'translatedType': 'out'})
            session.post_closing_cash_details(65)
            session.invalidate_recordset()
            session.update_closing_control_state_session('Done')
            self.assertTrue(session.close_session_from_ui()['successful'])
            rows = self.queue.search([('session_id', '=', session.id)])
            self.assertEqual(rows.mapped('kind'), ['session_open', 'cash', 'cash', 'session_close'])
            opening, incoming, outgoing, closing = rows
            self.assertEqual(closing.state, 'pending', closing.message)
            self.assertEqual(json.loads(closing.payload)['expected'], 65)
            opening.write(dict(state='sent', remote_session_id=42))
            with self.assertRaises(UserError):
                upload_close(closing, json.loads(closing.payload), Mock())

            def reply(**data):
                return Mock(status_code=200, json=lambda: data)

            info = reply(protocol=3, cash_move=True, session_close=True)
            responses = [info, requests.ConnectionError(), info,
                         reply(event=incoming.event, status='duplicate', session_id=42, line_id=91),
                         reply(event=outgoing.event, status='posted', session_id=42, line_id=92),
                         reply(event=closing.event, status='closed', session_id=42)]
            with patch('builtins.open', mock_open(read_data='test')), patch(
                    'requests.request', side_effect=responses) as send:
                self.queue._run_once()
                self.assertEqual(incoming.state, 'pending')
                self.queue._run_once()
                self.assertEqual([c.args[1].split('/')[-1] for c in send.call_args_list],
                                 ['bootstrap', 'cash', 'bootstrap', 'cash', 'cash', 'close'])
            self.assertEqual(outgoing.remote_cash_line_id, 92)
            self.assertEqual(closing.state, 'sent')

    def test_cash_movement_requires_manual_review(self):
        session, data = self.make_close()
        session.sudo().try_cash_in_out('in', 10, 'Change', {'translatedType': 'Cash In'})
        session.invalidate_recordset()
        self.assertEqual(capture_close(session, {}, False)['state'], 'review')
        self.assertEqual(self.send_close(data)['status'], 'review')
        self.assertEqual(session.state, 'opened')

    def test_empty_offline_shift_queue(self):
        self.close_empty()
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id)):
            session = self.open_new_session(20)
            session.post_closing_cash_details(20)
            session.invalidate_recordset()
            session.update_closing_control_state_session('No sales')
            self.assertTrue(session.close_session_from_ui()['successful'])
        rows = self.queue.search([('session_id', '=', session.id)])
        self.assertEqual(rows.mapped('kind'), ['session_open', 'session_close'])
        opening, closing = rows
        data = json.loads(closing.payload)
        self.assertEqual(data['notes'], 'No sales')
        self.assertEqual(data['counted'], 20)
        self.assertEqual(data['orders'], 0)
        send = Mock(return_value=dict(status='closed', session_id=42, event=closing.event))
        with self.assertRaises(UserError):
            upload_close(closing, data, send)
        send.assert_not_called()
        opening.write(dict(state='sent', remote_session_id=42))
        self.assertTrue(upload_close(closing, data, send))
        self.assertEqual(closing.state, 'sent')

    def test_unsent_sale_blocks_close(self):
        session, data = self.make_close()
        opening = self.queue.search([('event', '=', data['shift'])])
        opening.write(dict(origin=str(self.config.id), state='sent', remote_session_id=42))
        session.pilot_shift = data['shift']
        session.post_closing_cash_details(200)
        session.invalidate_recordset()
        session.update_closing_control_state_session('Local')
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id)):
            self.assertTrue(session.close_session_from_ui()['successful'])
        closing = self.queue.search([('session_id', '=', session.id), ('kind', '=', 'session_close')])
        send = Mock()
        with self.assertRaisesRegex(UserError, 'every sale'):
            upload_close(closing, json.loads(closing.payload), send)
        send.assert_not_called()

    def test_automatic_matching(self):
        self.device.pop('skus')
        self.tea.barcode = 'PILOT-001'
        self.sale['v'] = 2
        self.sale['lines'][0].update(key='', barcode=self.tea.barcode)
        self.sale['payments'][0].update(key='Local cash desk', kind='cash')
        validate(dict(self.sale, currency='PKR'))
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual(order.lines.product_id, self.tea)
        self.assertEqual(order.payment_ids.payment_method_id, self.cash_pm1)

    def test_conflicting_identifiers_and_restrictions(self):
        self.tea.barcode = 'PILOT-001'
        self.sale['lines'][0]['barcode'] = 'PILOT-002'
        self.assertEqual(self.receive()['status'], 'review')
        self.sale['lines'][0].update(key='', barcode=self.tea.barcode)
        self.device['skus'] = []
        self.assertEqual(self.receive()['status'], 'review')
        self.assertFalse(self.pos_session.order_ids)

    def test_payment_selection(self):
        methods = self.cash_pm1 | self.bank_pm1
        payment = dict(key='  ' + self.cash_pm1.name.swapcase() + ' ', kind='cash', amount=150)
        self.assertEqual(match_payment(methods, {}, payment), self.cash_pm1)
        payment.update(kind='bank', key=self.cash_pm1.name)
        with self.assertRaises(InvalidSale):
            match_payment(methods, {}, payment)
        payment['key'] = 'Unknown wallet'
        other = self.bank_pm1.copy(dict(name='Second bank'))
        with self.assertRaises(InvalidSale):
            match_payment(methods | other, {}, payment)

    def test_name_options_currency_and_split_payment(self):
        self.device.pop('skus')
        attr = self.env['product.attribute'].create(dict(name='Pilot size', create_variant='no_variant'))
        value = self.env['product.attribute.value'].create(dict(name='S', attribute_id=attr.id))
        self.tea.product_tmpl_id.write({'attribute_line_ids': [(0, 0, {
            'attribute_id': attr.id, 'value_ids': [(6, 0, value.ids)]})]})
        self.tea.product_tmpl_id.attribute_line_ids._update_product_template_attribute_values()
        self.tea.default_code = False
        self.sale.update(v=3, payments=[
            dict(key=self.cash_pm1.name, kind='cash', amount=100),
            dict(key=self.bank_pm1.name, kind='bank', amount=50)])
        self.sale['lines'][0].update(key='', barcode='', name=self.tea.name, variant=[],
                                     options=[['Pilot size', 'S']])
        validate(dict(self.sale, currency='USD'))
        self.sale['currency'] = 'EUR' if self.currency.name != 'EUR' else 'USD'
        self.assertEqual(self.receive()['status'], 'review')
        self.sale['currency'] = self.currency.name
        other = self.env['product.product'].create(dict(name=self.tea.name, available_in_pos=True))
        self.assertEqual(self.receive()['status'], 'review')
        other.active = False
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual(order.lines.attribute_value_ids.name, 'S')
        self.assertEqual(len(order.payment_ids), 2)

    def test_receipt_reference_and_replay(self):
        ref = 'Order 00009-001-0002'
        self.sale.update(v=3, pos_reference=ref)
        self.sale['lines'][0].update(barcode='', name=self.tea.name, variant=[], options=[])
        self.sale['payments'][0]['kind'] = 'cash'
        validate(self.sale)
        with self.assertRaises(ValueError):
            validate(dict(self.sale, pos_reference='  '))
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual(order.pos_reference, ref)
        self.assertEqual(order.uuid, self.sale['order'])
        self.assertEqual(self.receive(), dict(status='duplicate', order_id=order.id))
        row = self.queue.search([('order_id', '=', order.id)])
        self.assertEqual(row.origin, self.device['code'])
        # Reuse the isolated order as a till order to verify outgoing serialization.
        row.unlink()
        self.assertEqual(json.loads(order._queue_sale().payload)['pos_reference'], ref)

    def test_duplicate_after_close(self):
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual(order.state, 'paid')
        self.assertEqual(order.pos_reference, 'TEST/' + self.sale['order'])
        self.assertEqual(order.payment_ids.amount, 150)
        session = self.pos_session
        session.cash_register_balance_end_real = session.cash_register_balance_end
        session.action_pos_session_closing_control()
        self.assertEqual(session.move_id.state, 'posted')
        self.assertEqual(order.picking_ids.state, 'done')
        self.assertEqual(self.receive(), dict(status='duplicate', order_id=order.id))
        self.sale['total'] = 151
        self.assertEqual(self.receive()['status'], 'conflict')
        self.assertEqual(session.order_ids, order)

    def test_rollback_and_shift_isolation(self):
        self.sale['lines'][0]['unit'] = 140
        self.assertEqual(self.receive()['status'], 'review')
        self.assertFalse(self.pos_session.sync_source_shift)
        self.assertFalse(self.queue.search([('sale', '=', self.sale['order'])]))
        self.sale['lines'][0]['unit'] = 150
        self.assertEqual(self.receive()['status'], 'posted')
        self.sale.update(event=str(uuid4()), order=str(uuid4()), shift=str(uuid4()))
        self.assertEqual(self.receive()['status'], 'retry')
        self.assertEqual(len(self.pos_session.order_ids), 1)
