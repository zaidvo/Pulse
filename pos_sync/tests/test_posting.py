import json
import os
from datetime import timedelta
from unittest.mock import patch, mock_open, Mock
from uuid import uuid4
import requests

from odoo.tests import tagged
from odoo import fields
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

    def test_delayed_shift_times_and_replay(self):
        self.close_empty()
        start = fields.Datetime.now() - timedelta(days=2)
        stop = start + timedelta(hours=8)
        opening = dict(self.opening(), opened_at=fields.Datetime.to_string(start))
        with self.assertRaises(ValueError):
            self.queue._receive_opening(self.device, dict(opening, opened_at='yesterday'))
        self.assertEqual(self.queue._receive_opening(self.device, opening)['status'], 'opened')
        session = self.config.current_session_id
        self.assertEqual(session.start_at, start)
        self.sale['sold_utc'] = fields.Datetime.to_string(start + timedelta(hours=1))
        self.assertEqual(self.receive()['status'], 'posted')
        data = json.loads(capture_close(session, {}, False)['payload'])
        data.update(shift=session.sync_source_shift, counted=200,
                    closed_at=fields.Datetime.to_string(stop))
        before = fields.Datetime.to_string(start - timedelta(seconds=1))
        self.assertEqual(self.send_close(dict(data, closed_at=before))['status'], 'review')
        self.assertEqual(session.state, 'opened')
        self.assertEqual(self.send_close(data)['status'], 'closed')
        self.assertEqual(self.queue._receive_opening(self.device, opening)['status'], 'duplicate')
        self.assertEqual(self.send_close(data)['status'], 'duplicate')
        session.invalidate_recordset()
        self.assertEqual((session.start_at, session.stop_at), (start, stop))
        self.assertGreater(session.create_date, stop)
        self.assertEqual(session.move_id.state, 'posted')

    def test_offline_opening_and_order_sequence(self):
        self.close_empty()
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id),
                        POS_SYNC_URL='https://test.invalid'):
            session = self.open_new_session(50)
            session.set_opening_control(99, 'ignored')
            row = self.queue.search([('event', '=', session.pilot_shift)])
            self.assertEqual(row.state, 'pending')
            self.assertEqual(json.loads(row.payload)['cash'], 50)
            self.assertEqual(json.loads(row.payload)['opened_at'], fields.Datetime.to_string(session.start_at))
            self.sale['shift'] = session.pilot_shift
            sale = self.queue.create(dict(origin=row.origin, sale=self.sale['order'],
                                          event=self.sale['event'], payload=encode(self.sale), state='pending'))
            def reply(**data):
                return Mock(status_code=200, json=lambda: data)
            responses = [
                requests.ConnectionError(), reply(protocol=3, session_open=True),
                reply(protocol=3, session_open=True, session_times=True),
                reply(event=row.event, status='review', reason='Opening conflict'),
                reply(protocol=3, session_open=True, session_times=True),
                reply(event=row.event, status='duplicate', session_id=42),
                reply(event=sale.event, status='posted', order_id=123),
            ]
            with patch('builtins.open', mock_open(read_data='test')), patch(
                    'requests.request', side_effect=responses) as send:
                self.assertEqual(self.queue._run_once(), 0)
                self.assertEqual(self.queue._run_once(), 0)
                self.assertIn('18.0.9.0.0', row.message)
                self.assertEqual(self.queue._run_once(), 0)
                self.assertEqual((row.state, row.message), ('pending', 'Opening conflict'))
                self.assertEqual(sale.state, 'pending')
                self.assertEqual(self.queue._run_once(), 1)
                self.assertEqual([call.args[1].split('/')[-1] for call in send.call_args_list],
                                 ['bootstrap', 'bootstrap', 'bootstrap', 'open', 'bootstrap', 'open', 'push'])
            self.assertEqual(row.remote_session_id, 42)
            self.assertEqual(sale.remote_order_id, 123)

    def _outgoing(self, count):
        rows = []
        for _ in range(count):
            sale = dict(self.sale, event=str(uuid4()), order=str(uuid4()))
            rows.append(self.queue.create(dict(origin=str(self.config.id), sale=sale['order'],
                        event=sale['event'], payload=encode(sale), state='pending')))
        return rows

    def _upload(self, handler):
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id),
                        POS_SYNC_URL='https://test.invalid'), patch('builtins.open', mock_open(read_data='test')), patch(
                'requests.request', side_effect=handler):
            return self.queue._run_once()

    def test_sale_rejection_blocks_all_later_events_until_ack(self):
        a, b, c = self._outgoing(3)
        attempts = []
        original = b.payload

        def handle(method, url, json, **kwargs):
            event = json['event']
            attempts.append(event)
            reply = dict(event=event, status='posted', order_id=47)
            if event == b.event:
                self.assertEqual(encode(json), original)
                if attempts.count(event) == 1:
                    reply = dict(event=event, status='review', reason='Missing product')
                elif attempts.count(event) == 2:
                    raise requests.Timeout()
                else:
                    reply['status'] = 'duplicate'
            return Mock(status_code=200, json=lambda: reply)

        self.assertEqual(self._upload(handle), 1)
        self.assertEqual(attempts, [a.event, b.event])
        self.assertEqual((a.state, b.state, c.state), ('sent', 'pending', 'pending'))
        self.assertEqual(b.message, 'Missing product')
        self.assertEqual(self._upload(handle), 0)
        self.assertEqual(attempts, [a.event, b.event, b.event])
        self.assertEqual(self._upload(handle), 2)
        self.assertEqual(attempts, [a.event, b.event, b.event, b.event, c.event])
        self.assertFalse(b.message)
        self.assertEqual((b.state, c.state), ('sent', 'sent'))

    def test_unsupported_local_sale_blocks_next_batch(self):
        first, later = self._outgoing(2)
        first.write(dict(state='review', message='Unsupported sale'))
        for _ in range(2):
            self.assertEqual(self._upload(AssertionError('Skipped local hold')), 0)
        self.assertEqual((first.state, later.state), ('review', 'pending'))

    def test_legacy_rejected_sale_retried(self):
        result = self.receive()
        order = self.env['pos.order'].browse(result['order_id'])
        self.queue.search([('order_id', '=', order.id)]).unlink()
        row = order._queue_sale()
        row.write(dict(state='review', message='Line totals or taxes differ'))
        old = Mock(status_code=200, json=lambda: dict(protocol=3, pos_reference=True))
        self.assertEqual(self._upload([old]), 0)
        self.assertIn('18.0.11.0.0', row.message)
        info = Mock(status_code=200, json=lambda: dict(protocol=3, pos_reference=True, transaction_times=True))
        ok = Mock(status_code=200, json=lambda: dict(status='posted', event=row.event, order_id=29))
        self.assertEqual(self._upload([info, ok]), 1)
        self.assertEqual(row.state, 'sent')

    def test_batch_boundary_conflict_blocks_next_shift(self):
        rows = self._outgoing(11)
        shift = str(uuid4())
        opening = self.queue.create(dict(kind='session_open', session_id=self.pos_session.id,
            origin=str(self.config.id), event=shift, state='pending',
            payload=encode(dict(self.opening(), event=shift, shift=shift))))
        attempts = []

        def handle(method, url, json, **kwargs):
            event = json['event']
            attempts.append(event)
            status = 'conflict' if event == rows[9].event else 'posted'
            return Mock(status_code=200, json=lambda: dict(event=event, order_id=51, status=status))

        self.assertEqual(self._upload(handle), 9)
        self.assertEqual(self._upload(handle), 0)
        self.assertEqual(attempts, [r.event for r in rows[:10]] + [rows[9].event])
        self.assertEqual((rows[9].state, rows[10].state, opening.state), ('pending',)*3)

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

    def test_legacy_offline_close_keeps_valid_interval(self):
        session, data = self.make_close()
        data['closed_at'] = fields.Datetime.to_string(session.start_at - timedelta(hours=1))
        self.assertEqual(self.send_close(data)['status'], 'closed')
        self.assertGreaterEqual(session.stop_at, session.start_at)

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

            self.assertEqual(json.loads(incoming.payload)['business_date'], str(incoming.cash_line_id.date))
            self.assertEqual(json.loads(incoming.payload)['label'], 'in')
            self.assertEqual(json.loads(outgoing.payload)['label'], 'out')
            self._upload([reply(protocol=3, cash_move=True, transaction_times=True)])
            self.assertEqual(incoming.state, 'pending')
            self.assertIn('18.0.12.0.0', incoming.message)
            info = reply(protocol=3, cash_move=True, session_close=True, transaction_times=True, cash_label=True)
            responses = [info, requests.ConnectionError(), info,
                         reply(event=incoming.event, status='review', reason='Check journal'), info,
                         reply(event=incoming.event, status='duplicate', session_id=42, line_id=91),
                         reply(event=outgoing.event, status='posted', session_id=42, line_id=92),
                         reply(event=closing.event, status='review', reason='Accounting setup'), info,
                         reply(event=closing.event, status='closed', session_id=42)]
            with patch('builtins.open', mock_open(read_data='test')), patch(
                    'requests.request', side_effect=responses) as send:
                self.queue._run_once()
                self.assertEqual(incoming.state, 'pending')
                self.queue._run_once()
                self.assertEqual((incoming.state, incoming.message), ('pending', 'Check journal'))
                self.assertEqual(outgoing.state, 'pending')
                self.queue._run_once()
                self.assertEqual((closing.state, closing.message), ('pending', 'Accounting setup'))
                self.queue._run_once()
                self.assertEqual([c.args[1].split('/')[-1] for c in send.call_args_list],
                                 ['bootstrap', 'cash', 'bootstrap', 'cash', 'bootstrap', 'cash',
                                  'cash', 'close', 'bootstrap', 'close'])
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

    def test_original_payment_stock_and_change_times(self):
        sold = (fields.Datetime.now() - timedelta(days=2)).replace(hour=23, minute=59, second=55)
        def stamp(delta):
            return fields.Datetime.to_string(sold + timedelta(seconds=delta))

        self.sale.update(v=4, sold_utc=stamp(0), amount_return=10,
                         stock_times=[dict(transfer=stamp(6), moves=[
                             dict(product_line=0, move=stamp(5), lines=[stamp(4)])])],
                         payments=[dict(key=self.cash_pm1.name, kind='cash', amount=160, paid_utc=stamp(-17)),
                                   dict(key=self.cash_pm1.name, kind='cash', amount=-10, paid_utc=stamp(1))])
        self.sale['lines'][0].update(barcode='', name=self.tea.name, variant=[], options=[])
        validate(self.sale)
        with self.assertRaises(ValueError):
            validate(dict(self.sale, stock_times=[dict(transfer='bad', moves=[])]))
        with self.assertRaises(ValueError):
            validate(dict(self.sale, payments=[dict(self.sale['payments'][0], paid_utc='bad')]))
        self.sale['amount_return'] = 12
        self.assertEqual(self.receive()['status'], 'review')
        self.assertFalse(self.pos_session.order_ids)
        self.sale['amount_return'] = 10
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        self.assertEqual(self.receive()['status'], 'duplicate')
        order = self.pos_session.order_ids
        order.invalidate_recordset()
        self.assertEqual((order.amount_paid, order.amount_return), (150, 10))
        self.assertEqual(len(order.payment_ids), 2)
        self.assertEqual(order.payment_ids.filtered('is_change').amount, -10)
        self.assertEqual({p.amount: str(p.payment_date) for p in order.payment_ids},
                         {160: stamp(-17), -10: stamp(1)})
        pick = order.picking_ids
        self.assertEqual(str(pick.date_done), stamp(6))
        self.assertEqual(str(pick.move_ids.date), stamp(5))
        self.assertEqual(str(pick.move_line_ids.date), stamp(4))
        self.assertGreater(pick.create_date, pick.date_done)
        self.queue.search([('order_id', '=', order.id)]).unlink()
        row = order._queue_sale()
        self.assertEqual(row.state, 'pending', row.message)
        payload = json.loads(row.payload)
        self.assertEqual(payload['stock_times'], self.sale['stock_times'])
        self.assertEqual(payload['amount_return'], 10)
        self.assertCountEqual(payload['payments'], self.sale['payments'])

    def test_multiple_product_stock_dates(self):
        self.device['skus'].append('PILOT-SECOND')
        other = self.env['product.product'].create(dict(
            name='Second tea', default_code='PILOT-SECOND', available_in_pos=True,
            is_storable=True, taxes_id=[(5, 0, 0)], list_price=150))
        line = dict(self.sale['lines'][0], barcode='', variant=[], options=[], name=self.tea.name)
        date = '2026-01-01 12:00:'
        self.sale.update(v=4, amount_return=0, total=300,
                         lines=[line, dict(line, key='PILOT-SECOND', name=other.name)],
                         payments=[dict(key=self.cash_pm1.name, kind='cash', amount=300, paid_utc=date+'01')],
                         stock_times=[dict(transfer=date+'09', moves=[
                             dict(product_line=1, move=date+'07', lines=[date+'06']),
                             dict(product_line=0, move=date+'05', lines=[date+'04'])])])
        validate(self.sale)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        moves = self.pos_session.order_ids.picking_ids.move_ids
        self.assertEqual({m.product_id.id: str(m.date) for m in moves},
                         {other.id: date+'07', self.tea.id: date+'05'})

    def test_cash_labels_and_replay(self):
        self.close_empty()
        self.queue._receive_opening(self.device, self.opening())
        shift = self.sale['shift']
        now = fields.Datetime.now()
        for i, (direction, label) in enumerate([('in', 'in'), ('out', 'Sortie espèces')], 1):
            obj = dict(v=3, label=label, event=movement_id(shift, i), shift=shift, source_line=i,
                       currency=self.currency.name, direction=direction, amount=10,
                       reason='Test-1', moved_at=str(now), business_date=str(now.date()))
            with self.assertRaises(ValueError):
                validate_cash(dict(obj, label=' '))
            payload = validate_cash(obj)
            result = receive_cash(self.queue, self.device, obj, payload)
            self.assertEqual(result['status'], 'posted', result)
            line = self.env['account.bank.statement.line'].sudo().browse(result['line_id'])
            self.assertEqual(line.payment_ref, f'{line.pos_session_id.name}-{label}-Test-1')
            self.assertEqual(receive_cash(self.queue, self.device, obj, payload)['status'], 'duplicate')

    def test_delayed_cash_business_date_and_utc(self):
        self.close_empty()
        self.queue._receive_opening(self.device, self.opening())
        shift = self.sale['shift']
        when = (fields.Datetime.now() - timedelta(days=3)).replace(hour=22)
        day = when.date() + timedelta(days=1)
        obj = dict(v=2, event=movement_id(shift, 1), shift=shift, source_line=1,
                   currency=self.currency.name, direction='out', amount=10,
                   reason='Deposit', moved_at=str(when), business_date=str(day))
        payload = validate_cash(obj)
        with self.assertRaises(ValueError):
            validate_cash(dict(obj, business_date=str(day + timedelta(days=10))))
        with patch.object(type(self.config.company_id), '_get_violated_lock_dates', return_value=[day]):
            self.assertEqual(receive_cash(self.queue, self.device, obj, payload)['status'], 'review')
        self.assertFalse(self.config.current_session_id.sudo().statement_line_ids)
        self.assertFalse(self.queue.search([('event', '=', obj['event'])]))
        result = receive_cash(self.queue, self.device, obj, payload)
        self.assertEqual(result['status'], 'posted', result)
        self.assertEqual(receive_cash(self.queue, self.device, obj, payload)['status'], 'duplicate')
        line = self.config.current_session_id.sudo().statement_line_ids
        self.assertEqual(line.pos_sync_moved_at, when)
        self.assertEqual((line.date, line.move_id.date), (day, day))
        self.assertGreater(line.create_date, when)

    def test_missing_product_then_repair_and_replay(self):
        self.tea.available_in_pos = False
        for _ in range(2):
            response = self.receive()
            self.assertEqual(response['status'], 'review')
            self.assertIn('product', response['reason'])
            self.assertFalse(self.queue.search([('event', '=', self.sale['event'])]))
            self.assertFalse(self.pos_session.order_ids)
        self.tea.available_in_pos = True
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        self.assertEqual(self.receive(), dict(status='duplicate', order_id=result['order_id']))
        self.assertEqual(self.pos_session.order_ids.ids, [result['order_id']])
        self.assertEqual(len(self.pos_session.order_ids.payment_ids), 1)
        self.assertEqual(len(self.pos_session.order_ids.picking_ids), 1)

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
