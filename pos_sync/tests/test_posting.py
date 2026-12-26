import json
import os
from datetime import timedelta
from unittest.mock import patch, mock_open, Mock
from uuid import uuid4
import requests

from odoo.tests import tagged
from odoo import fields
from odoo.addons.point_of_sale.tests.common import TestPoSCommon

from ..protocol import encode, older_central_refuses, validate
from ..cash import cash_signature, movement_id, receive_cash, validate_cash
from ..posting import match_payment, InvalidSale
from ..closing import capture_close, receive_close, validate_close, upload_close
from odoo.exceptions import UserError, ValidationError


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

    def test_receipt_code_scoped_to_assigned_till(self):
        for role, config, expected in (
            ('till', self.config.id, f'POS{self.config.id:02d}'),
            ('central', self.config.id, False),
            ('till', -1, False),
            ('till', '', False),
            ('till', 'invalid', False),
        ):
            with patch.dict(os.environ, POS_SYNC_ROLE=role, POS_SYNC_CONFIG=str(config)):
                self.config.invalidate_recordset(['sync_receipt_code'])
                self.assertEqual(self.config.sync_receipt_code, expected)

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

    def test_cashier_sync_status(self):
        from odoo.tests.common import new_test_user
        from odoo.exceptions import AccessError
        user = new_test_user(self.env, login='status_cashier', groups='point_of_sale.group_pos_user',
                             company_id=self.config.company_id.id, company_ids=[(6, 0, self.config.company_id.ids)])
        config = self.config.with_user(user)
        first, later = self._outgoing(2)
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(config.id)):
            with self.assertRaises(AccessError):
                first.with_user(user).read(['payload'])
            self.assertEqual(config.till_sync_status()['sales']['count'], 2)
            self.assertEqual(self._upload([requests.Timeout()]), 0)
            self.assertEqual(config.till_sync_status()['sales']['label'], 'Retrying')
            first.write(dict(state='review', message='Unsupported sale: private test detail'))
            status = config.till_sync_status(True)['sales']
            self.assertEqual(status['label'], 'Blocked')
            self.assertNotIn('private test detail', str(status))
            self.assertNotIn(first.event, str(status))
            (first | later).write(dict(state='sent', message=False))
            status = config.till_sync_status(True)['sales']
            self.assertEqual(status['label'], 'Synced')
            self.assertTrue(status['last'])
            self.assertIn('connection', str(status['logs']))
            os.environ['POS_SYNC_ROLE'] = 'central'
            self.assertEqual(config.till_sync_status(), {})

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
        self.assertEqual(self._upload([info]), 0)
        self.assertIn('18.0.13.0.0', row.message)
        info = Mock(status_code=200, json=lambda: dict(protocol=3, pos_reference=True, transaction_times=True, sale_taxes=True, original_dates=True))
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

    def test_locked_legacy_close(self):
        self.close_empty()
        day = fields.Date.today() - timedelta(days=3)
        company = self.config.company_id.sudo()
        previous_lock = company.fiscalyear_lock_date
        company.fiscalyear_lock_date = day
        with self.assertRaises(ValidationError):
            self.queue._receive_opening(self.device, dict(self.opening(), opened_at=f'{day} 09:00:00'))
        # Legacy sessions opened at receipt time, so the close needs its own lock check.
        self.assertEqual(self.queue._receive_opening(self.device, self.opening())['status'], 'opened')
        self.sale['sold_utc'] = f'{day} 10:00:00'
        self.assertEqual(self.receive()['status'], 'posted')
        session = self.config.current_session_id
        data = json.loads(capture_close(session, {}, False)['payload'])
        data.update(shift=session.sync_source_shift, counted=200, closed_at=f'{day} 17:00:00', accounting_date=str(day))
        self.assertIn('locked', self.send_close(data)['reason'])
        self.assertEqual(session.state, 'opened')
        self.assertFalse(session.move_id or session.bank_payment_ids or session.statement_line_ids)
        company.fiscalyear_lock_date = previous_lock
        self.assertEqual(self.send_close(data)['status'], 'closed')

    def test_delayed_accounting_day(self):
        self.close_empty()
        start = (fields.Datetime.now() - timedelta(days=3)).replace(hour=14)
        stop = start.replace(hour=22)
        day = stop.date() + timedelta(days=1)  # After midnight at the till.
        stamp = fields.Datetime.to_string
        opening = dict(self.opening(), opened_at=stamp(start))
        self.assertEqual(self.queue._receive_opening(self.device, opening)['status'], 'opened')
        session = self.config.current_session_id
        self.sale.update(sold_utc=stamp(start + timedelta(hours=1)), payments=[
            dict(key=self.cash_pm1.name, amount=90), dict(key=self.bank_pm1.name, amount=60)])
        self.assertEqual(self.receive()['status'], 'posted')
        data = json.loads(capture_close(session, {}, False)['payload'])
        data.update(shift=session.sync_source_shift, counted=140, closed_at=stamp(stop), accounting_date=str(day))
        with self.assertRaises(ValueError):
            validate_close(dict(data, accounting_date='invalid'))
        result = self.send_close(data)
        self.assertEqual(result['status'], 'closed', result)
        moves = session.move_id | session.statement_line_ids.move_id | session.bank_payment_ids.move_id
        self.assertCountEqual(moves.mapped('amount_total'), [150, 90, 60])
        self.assertTrue(all(m.date == day and m.state == 'posted' for m in moves))
        self.assertEqual(session.stop_at, stop)
        self.assertEqual(self.send_close(data)['status'], 'duplicate')

    def test_close_reconciliation_replay_and_next_shift(self):
        session, data = self.make_close()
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

    def test_manual_refund_tax_and_payment_sign(self):
        tax = self.env['account.tax'].create(dict(
            name='Manual return VAT', amount=15, price_include_override='tax_excluded'))
        line = self._offline_tax_sale(tax)
        line.update(qty=-1, unit=25, subtotal=-25, tax_amount=-3.75, amount=-28.75)
        self.sale.update(total=-28.75)
        payment = self.sale['payments'][0]
        payment['amount'] = -28.75
        # Odoo accepts mixed refund lines; only older centrals refused them.
        mixed = dict(self.sale, payments=[dict(payment, amount=1), dict(payment, amount=-29.75)])
        validate(mixed)
        self.assertTrue(older_central_refuses(mixed))
        self.assertFalse(older_central_refuses(self.sale))
        validate(self.sale)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual((order.amount_total, order.amount_tax), (-28.75, -3.75))
        self.assertEqual(order.payment_ids.amount, -28.75)
        self.assertFalse(order.payment_ids.is_change)
        self.assertFalse(order.lines.refunded_orderline_id)

    def test_manual_refund_stock_duplicate_and_negative_method_close(self):
        self._offline_tax_sale(total=100)
        self.close_empty()
        line = self.sale['lines'][0]
        line.update(qty=-1, subtotal=-100, amount=-100)
        self.sale['total'] = -100
        for method in (self.cash_pm1, self.bank_pm1):
            with self.subTest(method=method.name), self.env.cr.savepoint() as case:
                self.sale['payments'][0].update(key=method.name, kind=method.type, amount=-100)
                validate(self.sale)
                for odd in (dict(amount_return=100), dict(lines=[dict(line, unit=-100, qty=1)]),
                            dict(lines=[dict(line, qty=0)])):
                    validate(dict(self.sale, **odd))
                    self.assertTrue(older_central_refuses(dict(self.sale, **odd)))
                opening = dict(self.opening(), cash=200)
                self.assertEqual(self.queue._receive_opening(self.device, opening)['status'], 'opened')
                session = self.config.current_session_id
                with self.env.cr.savepoint() as till:
                    self.assertEqual(self.receive()['status'], 'posted')
                    order = session.order_ids
                    self.queue.search([('order_id', '=', order.id)]).unlink()
                    row = order._queue_sale()
                    self.assertEqual(row.state, 'pending', row.message)
                    snapshot = json.loads(row.payload)
                    till.rollback()
                snapshot['shift'] = opening['shift']
                snapshot['event'] = self.sale['event']
                self.sale = snapshot
                validate(snapshot)
                result = self.receive()
                self.assertEqual(result['status'], 'posted', result)
                self.assertEqual(self.receive()['status'], 'duplicate')
                order = session.order_ids
                self.assertEqual(order.amount_paid, -100)
                self.assertEqual(order.amount_return, 0)
                self.assertFalse(order.payment_ids.is_change)
                self.assertEqual(order.picking_ids.move_ids.location_dest_id.usage, 'internal')
                self.assertEqual(order.picking_ids.move_ids.location_id.usage, 'customer')
                data = json.loads(capture_close(session, {}, False)['payload'])
                data.update(shift=opening['shift'], counted=100 if method.is_cash_count else 200)
                self.assertEqual(data['payments'][0]['amount'], -100)
                close = self.send_close(data)
                self.assertEqual(close['status'], 'closed', close)
                self.assertEqual(session.move_id.state, 'posted')
                case.rollback()

    def test_free_checkout_and_close(self):
        self.close_empty()
        for mode in ('no_payment', 'zero_payment', 'mixed'):
            with self.subTest(mode=mode), self.env.cr.savepoint() as case:
                self.assertEqual(self.queue._receive_opening(self.device, self.opening())['status'], 'opened')
                session = self.config.current_session_id
                paid = 150 if mode == 'mixed' else 0
                original = self.sale
                line = original['lines'][0]
                self.sale = dict(original, total=paid,
                    lines=[dict(line, discount=100, amount=0)] + ([line] if paid else []),
                    payments=[] if mode == 'no_payment' else [dict(key=self.cash_pm1.name, amount=paid)])
                with self.env.cr.savepoint() as till:
                    self.assertEqual(self.receive()['status'], 'posted')
                    order = session.order_ids
                    self.queue.search([('order_id', '=', order.id)]).unlink()
                    row = order._queue_sale()
                    self.assertEqual(row.state, 'pending', row.message)
                    snapshot = json.loads(row.payload)
                    till.rollback()
                self.sale = dict(snapshot, shift=session.sync_source_shift)
                validate(self.sale)
                if not paid:
                    with self.assertRaises(ValueError):
                        validate(dict(self.sale, lines=[]))
                    # A sale that is not free needs at least one payment line.
                    if not self.sale['payments']:
                        with self.assertRaises(ValueError):
                            validate(dict(self.sale, total=-1))
                    odds = [dict(amount_return=1), dict(lines=[dict(self.sale['lines'][0], qty=-1)])]
                    if self.sale['payments']:
                        odds.append(dict(total=-1))
                    for odd in odds:
                        validate(dict(self.sale, **odd))
                        self.assertTrue(older_central_refuses(dict(self.sale, **odd)))
                    if self.sale['payments']:
                        payment = self.sale['payments'][0]
                        odd = dict(self.sale, payments=[dict(payment, amount=1), dict(payment, amount=-1)])
                        validate(odd)
                        self.assertTrue(older_central_refuses(odd))
                    self.assertFalse(older_central_refuses(self.sale))
                self.assertEqual(self.receive()['status'], 'posted')
                self.assertEqual(self.receive()['status'], 'duplicate')
                self.assertEqual(session.order_ids.amount_paid, paid)
                self.assertEqual(len(session.order_ids.payment_ids), len(snapshot['payments']))
                self.assertEqual(session.order_ids.picking_ids.state, 'done')
                data = json.loads(capture_close(session, {}, False)['payload'])
                data.update(shift=session.sync_source_shift, counted=50+paid)
                self.assertEqual(self.send_close(data)['status'], 'closed')
                self.sale = original
                case.rollback()

    def test_cash_out_exceeds_opening_balance(self):
        self.close_empty()
        with self.env.cr.savepoint() as till:
            with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id)):
                session = self.open_new_session(20)
                session.try_cash_in_out('out', 500, 'Withdrawal', {'translatedType': 'out'})
                session.post_closing_cash_details(0)
                session.invalidate_recordset()
                session.update_closing_control_state_session('Test')
                self.assertTrue(session.close_session_from_ui()['successful'])
                rows = self.queue.search([('session_id', '=', session.id)], order='id')
                self.assertEqual(rows.mapped('state'), ['pending'] * 3)
                opening, cash, closing = [json.loads(row.payload) for row in rows]
                self.assertEqual(closing['expected'], -480)
            till.rollback()
        self.assertEqual(self.queue._receive_opening(self.device, opening)['status'], 'opened')
        self.assertEqual(receive_cash(self.queue, self.device, cash, validate_cash(cash))['status'], 'posted')
        validate_close(dict(closing, counted=-1))
        validate_close(dict(closing, opening=-1))
        for invalid in (dict(counted=float('inf')), dict(expected=False),
                        dict(expected=-10**11), dict(expected=float('nan'))):
            with self.assertRaises(ValueError):
                validate_close(dict(closing, **invalid))
        session = self.config.current_session_id
        self.assertEqual(self.send_close(closing)['status'], 'closed')
        self.assertEqual(session.cash_register_difference, 480)
        self.assertEqual(self.send_close(closing)['status'], 'duplicate')

    def test_negative_opening_and_booked_cash_amounts(self):
        # A negative count becomes the next opening float in Odoo. Cash moves
        # are sent as Odoo stored them: typed decimals kept, and a negative Cash Out is money in.
        self.close_empty()
        with self.env.cr.savepoint() as till:
            with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id)):
                session = self.open_new_session(-10)
                session.try_cash_in_out('out', 12.345, 'Rounded', {'translatedType': 'out'})
                session.try_cash_in_out('out', -50, 'Negative out', {'translatedType': 'out'})
                session.post_closing_cash_details(-20)
                session.invalidate_recordset()
                session.update_closing_control_state_session('Test')
                self.assertTrue(session.close_session_from_ui()['successful'])
                rows = self.queue.search([('session_id', '=', session.id)], order='id')
                self.assertEqual(rows.mapped('state'), ['pending'] * 4, rows.mapped('message'))
                opening, rounded, negative, closing = [json.loads(row.payload) for row in rows]
                self.assertEqual(opening['cash'], -10)
                self.assertEqual((rounded['direction'], rounded['amount']), ('out', 12.345))
                self.assertEqual((negative['direction'], negative['amount']), ('in', 50))
                self.assertEqual((closing['opening'], closing['counted']), (-10, -20))
            till.rollback()
        result = self.queue._receive_opening(self.device, opening)
        self.assertEqual(result['status'], 'opened', result)
        session = self.config.current_session_id
        self.assertEqual(session.cash_register_balance_start, -10)
        for cash in (rounded, negative):
            self.assertEqual(receive_cash(self.queue, self.device, cash, validate_cash(cash))['status'], 'posted')
        self.assertEqual(sorted(session.statement_line_ids.mapped('amount')), [-12.345, 50])
        result = self.send_close(closing)
        self.assertEqual(result['status'], 'closed', result)
        self.assertEqual(session.cash_register_balance_end_real, -20)

    def test_held_negative_opening_released_after_upgrade(self):
        self.close_empty()
        shift = str(uuid4())
        data = dict(self.opening(), event=shift, shift=shift, cash=-10)
        row = self.queue.create(dict(kind='session_open', origin=str(self.config.id), event=shift,
                                     session_id=self.pos_session.id, payload=encode(data),
                                     state='review', message='Invalid opening details'))
        flags = dict(protocol=3, session_open=True, session_times=True)
        old = Mock(status_code=200, json=lambda: flags)
        self.assertEqual(self._upload([old]), 0)
        self.assertEqual(row.state, 'pending')
        self.assertIn('18.0.23.0.0', row.message)
        new = Mock(status_code=200, json=lambda: dict(flags, negative_opening=True))
        opened = Mock(status_code=200, json=lambda: dict(event=shift, status='opened', session_id=7))
        self._upload([new, opened])
        self.assertEqual((row.state, row.remote_session_id), ('sent', 7))

    def test_unrounded_cash_waits_for_central_upgrade(self):
        self.close_empty()
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id)):
            session = self.open_new_session(0)
            session.try_cash_in_out('out', 12.345, 'Typed', {'translatedType': 'out'})
        opening, cash = self.queue.search([('session_id', '=', session.id)], order='id')
        flags = dict(protocol=3, session_open=True, session_times=True, cash_move=True,
                     cash_label=True, transaction_times=True, original_dates=True)
        shift = json.loads(opening.payload)['shift']
        old = Mock(status_code=200, json=lambda: flags)
        opened = Mock(status_code=200, json=lambda: dict(event=shift, status='opened', session_id=7))
        self._upload([old, opened])
        self.assertEqual((opening.state, cash.state), ('sent', 'pending'))
        self.assertIn('18.0.23.0.0', cash.message)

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
            info = reply(protocol=3, cash_move=True, session_close=True, transaction_times=True, cash_label=True, original_dates=True)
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

    def test_untracked_cash_movement_still_closes(self):
        session, data = self.make_close()
        session.sudo().try_cash_in_out('in', 10, 'Change', {'translatedType': 'Cash In'})
        session.invalidate_recordset()
        self.assertEqual(capture_close(session, {}, False)['state'], 'pending')
        result = self.send_close(data)
        self.assertEqual(result['status'], 'closed', result)
        self.assertEqual(session.move_id.state, 'posted')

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
        self.assertEqual(data['accounting_date'], str(fields.Date.context_today(session)))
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
        self.assertEqual(json.loads(closing.payload)['accounting_date'], str(session.move_id.date))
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

    def _rounded_checkout(self, gross, payments, cash_only=True):
        self.close_empty()
        rule = self.env['account.cash.rounding'].create(dict(
            name='Nearest five', rounding=5, rounding_method='HALF-UP',
            profit_account_id=self.company_data['default_account_revenue'].id,
            loss_account_id=self.company_data['default_account_expense'].id))
        self.config.write(dict(cash_rounding=True, rounding_method=rule.id,
                               only_round_cash_method=cash_only))
        self.open_new_session()
        with self.env.cr.savepoint() as checkout:
            orders = self.env['pos.order']
            order_id = orders._process_order(dict(
                name='Round test', uuid=str(uuid4()), date_order=self.sale['sold_utc'],
                session_id=self.pos_session.id, user_id=self.env.uid, state='paid',
                company_id=self.config.company_id.id, pricelist_id=self.config.pricelist_id.id,
                amount_total=gross, amount_tax=0, amount_paid=sum(a for _, a in payments),
                amount_return=0, to_invoice=False,
                lines=[(0, 0, dict(product_id=self.tea.id, qty=1, price_unit=gross,
                                   price_subtotal=gross, price_subtotal_incl=gross))],
                payment_ids=[(0, 0, dict(payment_method_id=method.id, amount=a,
                                         is_change=a < 0, payment_date=self.sale['sold_utc']))
                             for method, a in payments]), False)
            order = orders.browse(order_id)
            order.amount_return = -sum(a for _, a in payments if a < 0)
            row = order._queue_sale()
            self.assertEqual(row.state, 'pending', row.message)
            self.sale = json.loads(row.payload)
            checkout.rollback()
        self.assertEqual(self.sale['v'], 6)
        validate(self.sale)

    def test_round_up_change_and_close(self):
        self._rounded_checkout(997.5, [(self.cash_pm1, 1010), (self.cash_pm1, -10)])
        self.assertEqual(self.sale['rounding'], 2.5)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual((order.amount_total, order.amount_paid, order.amount_return), (997.5, 1000, 10))
        self.assertEqual(len(order.payment_ids), 2)
        self.assertEqual(self.receive()['status'], 'duplicate')
        self.pos_session.post_closing_cash_details(1000)
        self.pos_session.update_closing_control_state_session('Rounding')
        self.assertTrue(self.pos_session.close_session_from_ui()['successful'])
        journal = self.pos_session.move_id
        self.assertEqual(journal.state, 'posted')
        self.assertEqual(journal.line_ids.filtered(lambda l: l.name == 'Rounding line').balance, -2.5)

    def test_round_split_posts_as_the_till_rounded(self):
        self._rounded_checkout(998, [(self.bank_pm1, 101), (self.cash_pm1, 895)])
        self.assertEqual(self.sale['rounding'], -2)
        # The till's own rule is not compared with central's.
        self.sale['rounding_rule']['step'] = 10
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual((order.amount_total, order.amount_paid), (998, 996))

    def test_card_unrounded_when_cash_only(self):
        self._rounded_checkout(997, [(self.bank_pm1, 997)])
        self.assertEqual(self.sale['rounding'], 0)
        self.assertEqual(self.receive()['status'], 'posted')

    def test_round_down_all_methods_and_close(self):
        self._rounded_checkout(997, [(self.cash_pm1, 995)], cash_only=False)
        self.assertEqual(self.sale['rounding'], -2)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        self.pos_session.post_closing_cash_details(995)
        self.pos_session.update_closing_control_state_session('Rounding loss')
        self.assertTrue(self.pos_session.close_session_from_ui()['successful'])
        journal = self.pos_session.move_id
        self.assertEqual(journal.state, 'posted')
        self.assertEqual(journal.line_ids.filtered(lambda l: l.name == 'Rounding line').balance, 2)

    def _offline_tax_sale(self, tax=None, total=115):
        self.tea.taxes_id = tax or self.env['account.tax']
        self.sale.update(total=total, shift=self.pos_session.pilot_shift)
        self.sale['lines'][0].update(unit=100, amount=total)
        self.sale['payments'][0]['amount'] = total
        with self.env.cr.savepoint() as checkout:
            result = self.receive()
            self.assertEqual(result['status'], 'posted', result)
            order = self.env['pos.order'].browse(result['order_id'])
            self.queue.search([('order_id', '=', order.id)]).unlink()
            row = order._queue_sale()
            self.assertEqual(row.state, 'pending', row.message)
            snapshot = json.loads(row.payload)
            checkout.rollback()
        self.sale = snapshot
        self.assertEqual(self.sale['v'], 5)
        validate(self.sale)
        return snapshot['lines'][0]

    def test_archived_tax_posts_and_closes_with_original_amount(self):
        old, new = self.env['account.tax'].create([
            dict(name='Snapshot %s' % rate, amount=rate, price_include_override='tax_excluded')
            for rate in (15, 18)])
        line = self._offline_tax_sale(old)
        self.assertEqual((line['subtotal'], line['tax_amount'], line['amount']), (100, 15, 115))
        self.assertEqual(line['taxes'][0]['sync_uuid'], old.sync_uuid)
        self.tea.taxes_id = new
        old.active = False
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual(order.lines.tax_ids, old)
        self.assertEqual((order.amount_total, order.amount_tax), (115, 15))
        self.assertEqual(self.tea.taxes_id, new)
        self.assertEqual(self.receive()['status'], 'duplicate')
        self.pos_session.post_closing_cash_details(115)
        self.pos_session.update_closing_control_state_session('Historical tax')
        self.assertTrue(self.pos_session.close_session_from_ui()['successful'])
        journal = self.pos_session.move_id
        self.assertEqual(journal.state, 'posted')
        self.assertEqual(sum(journal.line_ids.filtered(lambda l: l.tax_line_id == old).mapped('balance')), -15)

    def test_untaxed_sale_stays_untaxed(self):
        line = self._offline_tax_sale(total=100)
        self.assertEqual(line['taxes'], [])
        self.tea.taxes_id = self.env['account.tax'].create(dict(
            name='New included tax', amount=20, price_include_override='tax_included'))
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertFalse(order.lines.tax_ids)
        self.assertEqual(order.amount_tax, 0)

    def test_unverifiable_tax_never_posts(self):
        tax = self.env['account.tax'].create(dict(name='Original included', amount=15,
                                                 price_include_override='tax_included'))
        line = self._offline_tax_sale(tax, 100)
        line['taxes'] *= 2
        with self.assertRaises(ValueError):
            validate(self.sale)
        line['taxes'].pop()
        tax.amount = 18
        self.assertIn('calculation changed', self.receive()['reason'])
        line['taxes'][0]['sync_uuid'] = str(uuid4())
        self.assertIn('missing', self.receive()['reason'])
        self.assertFalse(self.pos_session.order_ids)
        self.assertFalse(self.queue.search([('sale', '=', self.sale['order'])]))

    def test_original_payment_stock_and_change_times(self):
        sold = (fields.Datetime.now() - timedelta(days=2)).replace(hour=23, minute=59, second=55)
        def stamp(delta):
            return fields.Datetime.to_string(sold + timedelta(seconds=delta))

        self.sale.update(v=4, sold_utc=stamp(0), amount_return=10,
                         stock_times=[dict(transfer=stamp(6), scheduled=stamp(2), moves=[
                             dict(product_line=0, move=stamp(5), lines=[stamp(4)])])],
                         payments=[dict(key=self.cash_pm1.name, kind='cash', amount=160, paid_utc=stamp(-17)),
                                   dict(key=self.cash_pm1.name, kind='cash', amount=-10, paid_utc=stamp(1))])
        self.sale['lines'][0].update(barcode='', name=self.tea.name, variant=[], options=[])
        validate(self.sale)
        with self.assertRaises(ValueError):
            validate(dict(self.sale, stock_times=[dict(transfer='bad', moves=[])]))
        with self.assertRaises(ValueError):
            validate(dict(self.sale, payments=[dict(self.sale['payments'][0], paid_utc='bad')]))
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
        self.assertEqual(str(pick.scheduled_date), stamp(2))
        with self.assertRaises(UserError), self.env.cr.savepoint():
            pick.scheduled_date = stamp(3)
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

    def _check_stock_allocation(self, quantities, till_lines, central_lines):
        root = self.config.picking_type_id.default_location_src_id
        quant = self.env['stock.quant']
        locations = root
        if len(quantities) > 1:
            locations = self.env['stock.location'].create([
                dict(name='Shelf %s' % i, location_id=root.id, usage='internal')
                for i in range(len(quantities))])
        for location, qty in zip(locations, quantities):
            quant._update_available_quantity(self.tea, location, qty)
        date = '2026-01-01 12:00:'
        self.sale['lines'][0].update(qty=5, amount=750, subtotal=750, tax_amount=0,
                                     taxes=[], barcode='', name=self.tea.name, variant=[], options=[])
        self.sale.update(v=5, amount_return=0, total=750,
                         payments=[dict(key=self.cash_pm1.name, kind='cash', amount=750, paid_utc=date+'01')],
                         stock_times=[dict(transfer=date+'06', scheduled=date+'02', moves=[
                             dict(product_line=0, move=date+'05', lines=[date+'04'] * till_lines)])])
        validate(self.sale)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        self.assertEqual(self.receive()['status'], 'duplicate')
        self.env.flush_all()
        self.env.invalidate_all()
        pick = self.pos_session.order_ids.picking_ids
        self.assertEqual(pick.state, 'done')
        self.assertEqual(len(pick.move_line_ids), central_lines)
        self.assertEqual(pick.move_line_ids.location_id, locations)
        self.assertEqual(sum(pick.move_line_ids.mapped('quantity')), 5)
        self.assertEqual(quant._get_available_quantity(self.tea, root, allow_negative=True), sum(quantities) - 5)
        self.assertEqual(str(pick.scheduled_date), date+'02')
        self.assertEqual(str(pick.date_done), date+'06')
        self.assertTrue(all(str(line.date) == date+'05' for line in pick.move_line_ids))

    def test_central_stock_shortage(self):
        self._check_stock_allocation([3], till_lines=1, central_lines=2)

    def test_central_stock_split_between_shelves(self):
        self._check_stock_allocation([3, 3], till_lines=1, central_lines=2)

    def test_central_stock_single_allocation(self):
        self._check_stock_allocation([10], till_lines=2, central_lines=1)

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
        for i, (direction, label) in enumerate([('in', 'in'), ('out', 'Sortie espÃ¨ces')], 1):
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
        self.sale['lines'][0]['key'] = 'NOT-ON-CENTRAL'
        self.assertEqual(self.receive()['status'], 'review')
        self.assertFalse(self.pos_session.sync_source_shift)
        self.assertFalse(self.queue.search([('sale', '=', self.sale['order'])]))
        self.sale['lines'][0]['key'] = 'PILOT-TEA'
        self.assertEqual(self.receive()['status'], 'posted')
        self.sale.update(event=str(uuid4()), order=str(uuid4()), shift=str(uuid4()))
        self.assertEqual(self.receive()['status'], 'retry')
        self.assertEqual(len(self.pos_session.order_ids), 1)

    # Global Discounts (pos_discount): one negative line per tax group for the
    # register's discount product. Skipped when pos_discount is not installed.

    def _enable_global_discount(self):
        if 'discount_product_id' not in self.config._fields:
            self.skipTest('Global Discounts (pos_discount) is not installed')
        self.disc = self.env.ref('pos_discount.product_product_consumable')
        self.close_empty()
        self.config.write(dict(module_pos_discount=True, discount_product_id=self.disc.id))
        self.assertEqual(self.queue._receive_opening(self.device, self.opening())['status'], 'opened')
        self.pos_session = self.config.current_session_id
        self.vat = self.env['account.tax'].create(dict(
            name='Discount VAT', amount=15, price_include_override='tax_excluded'))
        self.cake = self.env['product.product'].create(dict(
            name='Test cake', default_code='PILOT-CAKE', available_in_pos=True,
            taxes_id=[(5, 0, 0)], list_price=40))
        self.device['skus'].append('PILOT-CAKE')

    def _discount_checkout(self, items, pc):
        """Check out on the till like pos_discount does and return the queued payload."""
        currency, untaxed = self.currency, self.env['account.tax']
        rows, bases = list(items), {}
        for _, qty, price, taxes in items:
            bases[taxes] = bases.get(taxes, 0) + qty * price
        rows += [(self.disc, 1, -pc / 100 * base, taxes) for taxes, base in bases.items()]
        lines, total, tax = [], 0, 0
        for product, qty, price, taxes in rows:
            amounts = (taxes or untaxed).compute_all(price, currency, qty, product=product)
            lines.append((0, 0, dict(product_id=product.id, qty=qty, price_unit=price,
                                     tax_ids=[(6, 0, taxes.ids)],
                                     price_subtotal=amounts['total_excluded'],
                                     price_subtotal_incl=amounts['total_included'])))
            total += amounts['total_included']
            tax += amounts['total_included'] - amounts['total_excluded']
        total = currency.round(total)
        with self.env.cr.savepoint() as checkout:
            orders = self.env['pos.order']
            order_id = orders._process_order(dict(
                name='Discount test', uuid=str(uuid4()), date_order=self.sale['sold_utc'],
                session_id=self.pos_session.id, user_id=self.env.uid, state='paid',
                company_id=self.config.company_id.id, pricelist_id=self.config.pricelist_id.id,
                amount_total=total, amount_tax=currency.round(tax), amount_paid=total,
                amount_return=0, to_invoice=False, lines=lines,
                payment_ids=[(0, 0, dict(payment_method_id=self.cash_pm1.id, amount=total,
                                         payment_date=self.sale['sold_utc']))] if total else []), False)
            row = orders.browse(order_id)._queue_sale()
            self.assertEqual(row.state, 'pending', row.message)
            sale = json.loads(row.payload)
            checkout.rollback()
        validate(sale)
        return sale

    def test_global_discount_per_tax_group_posts_and_closes(self):
        self._enable_global_discount()
        sale = self._discount_checkout([(self.tea, 1, 120, self.vat), (self.cake, 1, 40, self.env['account.tax'])], 10)
        discounts = [l for l in sale['lines'] if l.get('global_discount')]
        self.assertEqual(sorted((l['key'], l['qty'], l['unit'], len(l['taxes'])) for l in discounts),
                         [('DISC', 1, -12.0, 1), ('DISC', 1, -4.0, 0)])
        self.assertFalse(any('global_discount' in l for l in sale['lines'][:2]))
        self.assertEqual(sale['total'], 160.2)
        self.sale = dict(sale, shift=self.pos_session.sync_source_shift)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        self.assertEqual(self.receive()['status'], 'duplicate')
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual((order.amount_total, order.amount_tax, order.amount_paid), (160.2, 16.2, 160.2))
        posted = order.lines.filtered(lambda l: l.product_id == self.disc)
        self.assertEqual(sorted((l.price_unit, l.price_subtotal_incl, l.tax_ids.ids) for l in posted),
                         [(-12.0, -13.8, self.vat.ids), (-4.0, -4.0, [])])
        session = self.pos_session
        data = json.loads(capture_close(session, {}, False)['payload'])
        data.update(shift=session.sync_source_shift, counted=210.2)
        close = self.send_close(data)
        self.assertEqual(close['status'], 'closed', close)
        move = session.move_id
        self.assertEqual(move.state, 'posted')
        self.assertAlmostEqual(sum(move.line_ids.filtered('tax_line_id').mapped('balance')), -16.2)
        income = move.line_ids.filtered(lambda l: l.account_id.account_type == 'income' and not l.tax_line_id)
        self.assertAlmostEqual(sum(income.mapped('balance')), -144)

    def test_full_global_discount_is_free_sale(self):
        self._enable_global_discount()
        sale = self._discount_checkout([(self.tea, 1, 100, self.vat)], 100)
        self.assertEqual((sale['total'], sale['payments']), (0, []))
        odd = dict(sale, payments=[dict(key=self.cash_pm1.name, kind='cash', amount=0,
                                        paid_utc=sale['sold_utc'])], amount_return=1)
        validate(odd)
        self.assertTrue(older_central_refuses(odd))
        self.assertFalse(older_central_refuses(sale))
        self.sale = dict(sale, shift=self.pos_session.sync_source_shift)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual((order.amount_total, len(order.lines)), (0, 2))

    def test_global_discount_rejections(self):
        self._enable_global_discount()
        sale = self._discount_checkout([(self.tea, 1, 120, self.vat)], 10)
        product, discount = sale['lines']
        plain = {k: v for k, v in discount.items() if k != 'global_discount'}
        with self.assertRaises(ValueError):
            validate(dict(sale, lines=[product, dict(discount, global_discount=1)]))
        # Shapes Odoo's own discount button never makes. Validated as sent;
        # only older centrals refused them.
        for lines in ([product, plain],
                      [dict(product, global_discount=True), discount],
                      [product, dict(discount, qty=-1, amount=13.8)],
                      [product, dict(discount, discount=5)]):
            with self.subTest(lines=lines):
                validate(dict(sale, lines=lines))
                self.assertTrue(older_central_refuses(dict(sale, lines=lines)))
        self.assertFalse(older_central_refuses(sale))
        self.sale = dict(sale, shift=self.pos_session.sync_source_shift)
        for change, reason in ((lambda: self.disc.write(dict(default_code='OTHER')), 'reference differs'),
                               (lambda: self.config.write(dict(discount_product_id=False)), 'not enabled')):
            with self.env.cr.savepoint() as case:
                change()
                result = self.receive()
                self.assertEqual(result['status'], 'review')
                self.assertIn(reason, result['reason'])
                case.rollback()
        self.assertEqual(self.receive()['status'], 'posted')

    def test_global_discount_waits_for_central_upgrade(self):
        self._enable_global_discount()
        sale = self._discount_checkout([(self.tea, 1, 120, self.vat)], 10)
        row = self.queue.create(dict(origin=str(self.config.id), sale=sale['order'],
                                     event=sale['event'], payload=encode(sale), state='pending'))
        caps = dict(protocol=3, pos_reference=True, transaction_times=True, sale_taxes=True,
                    original_dates=True)
        self.assertEqual(self._upload([Mock(status_code=200, json=lambda: caps)]), 0)
        self.assertIn('18.0.19.0.0', row.message)
        new = Mock(status_code=200, json=lambda: dict(caps, global_discount=True))
        ok = Mock(status_code=200, json=lambda: dict(status='posted', event=row.event, order_id=31))
        self.assertEqual(self._upload([new, ok]), 1)
        self.assertEqual(row.state, 'sent')

    # Customer Info (pos_cashier_restrictions): optional name and phone typed at
    # the till. Skipped when that add-on is not installed.

    def _enable_customer_info(self):
        if 'contact_name' not in self.env['pos.order']._fields:
            self.skipTest('Customer Info (pos_cashier_restrictions) is not installed')
        self.close_empty()
        self.assertEqual(self.queue._receive_opening(self.device, self.opening())['status'], 'opened')
        self.pos_session = self.config.current_session_id

    def _contact_checkout(self, **contact):
        """Sell one tea on the till with the given Customer Info and return the queued payload."""
        with self.env.cr.savepoint() as checkout:
            orders = self.env['pos.order']
            order_id = orders._process_order(dict(
                name='Contact test', uuid=str(uuid4()), date_order=self.sale['sold_utc'],
                session_id=self.pos_session.id, user_id=self.env.uid, state='paid',
                company_id=self.config.company_id.id, pricelist_id=self.config.pricelist_id.id,
                amount_total=150, amount_tax=0, amount_paid=150, amount_return=0, to_invoice=False,
                lines=[(0, 0, dict(product_id=self.tea.id, qty=1, price_unit=150, tax_ids=[(6, 0, [])],
                                   price_subtotal=150, price_subtotal_incl=150))],
                payment_ids=[(0, 0, dict(payment_method_id=self.cash_pm1.id, amount=150,
                                         payment_date=self.sale['sold_utc']))],
                **contact), False)
            order = orders.browse(order_id)
            self.assertEqual((order.contact_name, order.contact_phone),
                             (contact.get('contact_name', False), contact.get('contact_phone', False)))
            row = order._queue_sale()
            self.assertEqual(row.state, 'pending', row.message)
            sale = json.loads(row.payload)
            checkout.rollback()
        validate(sale)
        return dict(sale, shift=self.pos_session.sync_source_shift)

    def test_customer_info_syncs_when_filled(self):
        self._enable_customer_info()
        for contact in (dict(contact_name='Ali Khan', contact_phone='03001234567'),
                        dict(contact_name='Ali Khan'),
                        dict(contact_phone='03001234567'),
                        dict(),
                        dict(contact_name='   ', contact_phone='')):
            with self.subTest(contact=contact):
                sale = self._contact_checkout(**contact)
                sent = {k: v.strip() for k, v in contact.items() if v.strip()}
                self.assertEqual({k: sale[k] for k in ('contact_name', 'contact_phone') if k in sale}, sent)
                self.sale = sale
                result = self.receive()
                self.assertEqual(result['status'], 'posted', result)
                self.assertEqual(self.receive()['status'], 'duplicate')
                order = self.env['pos.order'].browse(result['order_id'])
                self.assertEqual((order.contact_name, order.contact_phone),
                                 (sent.get('contact_name', False), sent.get('contact_phone', False)))

    def test_customer_info_never_rejects_a_sale(self):
        self._enable_customer_info()
        sale = self._contact_checkout()
        for contact, stored in (
                (dict(contact_name=' A name that is far too long ', contact_phone='0300-123 4567 89'),
                 ('A name that is far t', '0300-123 45')),
                (dict(contact_name=123, contact_phone=None), (False, False)),
                (dict(contact_name='', contact_phone='   '), (False, False))):
            with self.subTest(contact=contact):
                self.sale = dict(sale, event=str(uuid4()), order=str(uuid4()), **contact)
                validate(self.sale)
                result = self.receive()
                self.assertEqual(result['status'], 'posted', result)
                order = self.env['pos.order'].browse(result['order_id'])
                self.assertEqual((order.contact_name, order.contact_phone), stored)

    # Central copies what the till completed: it does not recompute or compare
    # amounts, change, rounding or closing figures.

    def test_change_typed_as_a_payment_posts_as_sent(self):
        # Paying 100 for 80.50, then tapping Cash again: Odoo adds a -19.50 line
        # and saves no change. The till accepted it, so central does too.
        self.sale.update(v=4, total=80.5, amount_return=0, stock_times=[], payments=[
            dict(key=self.cash_pm1.name, kind='cash', amount=100, paid_utc='2026-01-01 12:00:00'),
            dict(key=self.cash_pm1.name, kind='cash', amount=-19.5, paid_utc='2026-01-01 12:00:20')])
        self.sale['lines'][0].update(unit=80.5, amount=80.5, barcode='', name=self.tea.name,
                                     variant=[], options=[])
        validate(self.sale)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual((order.amount_total, order.amount_paid, order.amount_return), (80.5, 80.5, 0))
        self.assertEqual(sorted(order.payment_ids.mapped('amount')), [-19.5, 100])
        self.assertEqual(self.receive()['status'], 'duplicate')

    def test_change_on_card_posts_as_sent(self):
        # Paying Cash 210 for 150, then tapping Card: Odoo adds Card -60 and
        # saves no change. The till accepted it, so central does too.
        self.sale.update(v=4, amount_return=0, stock_times=[], payments=[
            dict(key=self.cash_pm1.name, kind='cash', amount=210, paid_utc='2026-01-01 12:00:00'),
            dict(key=self.bank_pm1.name, kind='bank', amount=-60, paid_utc='2026-01-01 12:00:20')])
        self.sale['lines'][0].update(barcode='', name=self.tea.name, variant=[], options=[])
        self.assertTrue(older_central_refuses(self.sale))
        validate(self.sale)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual((order.amount_total, order.amount_paid, order.amount_return), (150, 150, 0))
        card = order.payment_ids.filtered(lambda p: p.payment_method_id == self.bank_pm1)
        self.assertEqual((card.amount, card.is_change), (-60, False))

    def test_sales_odoo_accepts_are_not_judged(self):
        line = self.sale['lines'][0]
        for change in (dict(qty=0, amount=0), dict(unit=-5, amount=-5), dict(discount=120, amount=-30)):
            sale = dict(self.sale, lines=[dict(line, **change)])
            validate(sale)
            self.assertTrue(older_central_refuses(sale))
        free = dict(self.sale, total=0, payments=[dict(key=self.cash_pm1.name, amount=10),
                                                  dict(key=self.cash_pm1.name, amount=-10)])
        validate(free)
        self.assertTrue(older_central_refuses(free))
        self.assertFalse(older_central_refuses(self.sale))

    def test_held_sale_released_after_checks_removed(self):
        self.sale.update(payments=[dict(key=self.cash_pm1.name, kind='cash', amount=210),
                                   dict(key=self.bank_pm1.name, kind='bank', amount=-60)], v=2)
        self.sale['lines'][0]['barcode'] = ''
        result = self.receive()
        order = self.env['pos.order'].browse(result['order_id'])
        self.queue.search([('order_id', '=', order.id)]).unlink()
        row = order._queue_sale()
        self.assertEqual(row.state, 'pending')
        # An older till held this sale locally.
        row.write(dict(state='review', message='Unsupported sale'))
        flags = dict(protocol=3, pos_reference=True, transaction_times=True, sale_taxes=True, original_dates=True)
        old = Mock(status_code=200, json=lambda: flags)
        self.assertEqual(self._upload([old]), 0)
        self.assertIn('18.0.22.0.0', row.message)
        new = Mock(status_code=200, json=lambda: dict(flags, exact_sale=True))
        ok = Mock(status_code=200, json=lambda: dict(status='posted', event=row.event, order_id=29))
        self.assertEqual(self._upload([new, ok]), 1)
        self.assertEqual((row.state, row.remote_order_id), ('sent', 29))

    def test_sale_with_customer_stays_held(self):
        result = self.receive()
        order = self.env['pos.order'].browse(result['order_id'])
        self.queue.search([('order_id', '=', order.id)]).unlink()
        order.partner_id = self.env['res.partner'].create(dict(name='Held customer'))
        row = order._queue_sale()
        self.assertEqual((row.state, row.message), ('review', 'Unsupported sale'))
        self.assertEqual(self._upload(AssertionError('Skipped local hold')), 0)
        self.assertEqual(row.state, 'review')

    def test_line_and_total_figures_copied_as_sent(self):
        tax = self.env['account.tax'].create(dict(
            name='Copied VAT', amount=15, price_include_override='tax_excluded'))
        line = self._offline_tax_sale(tax)
        # Figures central would have calculated differently are kept as sent.
        line.update(tax_amount=15.01, amount=115.01)
        self.sale['total'] = 115.01
        self.sale['payments'][0]['amount'] = 115.01
        validate(self.sale)
        result = self.receive()
        self.assertEqual(result['status'], 'posted', result)
        order = self.env['pos.order'].browse(result['order_id'])
        self.assertEqual((order.amount_total, order.amount_tax, order.amount_paid), (115.01, 15.01, 115.01))
        self.assertEqual((order.lines.price_subtotal, order.lines.price_subtotal_incl), (100, 115.01))

    def test_close_takes_till_figures(self):
        session, data = self.make_close()
        changed = dict(data, expected=199, orders=0, signature='0' * 64,
                       payments=[dict(data['payments'][0], amount=149)])
        result = self.send_close(changed)
        self.assertEqual(result['status'], 'closed', result)
        self.assertEqual(session.cash_register_balance_end_real, 200)
        self.assertEqual(session.move_id.state, 'posted')

    def test_card_difference_and_negative_count_close(self):
        self.close_empty()
        self.assertEqual(self.queue._receive_opening(self.device, self.opening())['status'], 'opened')
        session = self.config.current_session_id
        self.sale['payments'] = [dict(key=self.bank_pm1.name, amount=150)]
        self.assertEqual(self.receive()['status'], 'posted')
        captured = capture_close(session, {self.bank_pm1.id: -5, self.cash_pm1.id: 0}, False)
        self.assertEqual(captured['state'], 'pending', captured['message'])
        data = json.loads(captured['payload'])
        self.assertEqual(data['bank_diffs'], [dict(key=self.bank_pm1.name, kind='bank', amount=-5)])
        for invalid in ([], [dict(key=self.bank_pm1.name, kind='cash', amount=-5)],
                        [dict(key=self.bank_pm1.name, kind='bank', amount=0)]):
            with self.assertRaises(ValueError):
                validate_close(dict(data, bank_diffs=invalid))
        data.update(shift=session.sync_source_shift, counted=-10)
        with patch.object(type(session), 'close_session_from_ui', autospec=True,
                          side_effect=type(session).close_session_from_ui) as close:
            result = self.send_close(data)
        self.assertEqual(result['status'], 'closed', result)
        self.assertEqual(close.call_args.args[1], [(self.bank_pm1.id, -5)])
        self.assertEqual(session.cash_register_balance_end_real, -10)
        self.assertEqual(session.cash_register_difference, -60)
        self.assertEqual(session.move_id.state, 'posted')

    def test_new_close_details_wait_for_central_upgrade(self):
        session = self.pos_session
        opening = self.queue.create(dict(kind='session_open', origin=str(self.config.id), session_id=session.id,
                                         event=session.pilot_shift, payload='{}', state='sent',
                                         remote_session_id=42))
        payload = json.loads(capture_close(session, {self.bank_pm1.id: 3}, False)['payload'])
        row = self.queue.create(dict(kind='session_close', origin=str(self.config.id), session_id=session.id,
                                     event=payload['event'], payload=encode(payload), state='pending'))
        caps = dict(protocol=3, session_close=True, transaction_times=True, original_dates=True)
        self.assertEqual(self._upload([Mock(status_code=200, json=lambda: caps)]), 0)
        self.assertEqual(row.state, 'pending')
        self.assertIn('18.0.21.0.0', row.message)
        self.assertEqual(opening.state, 'sent')
