"""Reconcile a closed till shift before invoking native Odoo closing control."""
import hashlib
import json
import math
import re
import uuid
from collections import defaultdict

from odoo import fields
from odoo.exceptions import UserError

from .posting import InvalidSale, match_payment, restore_stock_times
from .protocol import encode, shift_time
from .cash import cash_signature, verified_cash


def _orders(session):
    return session.get_session_orders().filtered(lambda o: o.state != 'cancel')


def _signature(orders, currency):
    # Compare exact order identities, totals and tax without sending an unbounded list.
    rows = sorted((o.uuid, currency.round(o.amount_total), currency.round(o.amount_tax),
                   currency.round(o.amount_paid)) for o in orders)
    return hashlib.sha256(encode(rows).encode()).hexdigest()


def _totals(orders, currency):
    amounts = defaultdict(float)
    for payment in orders.payment_ids:
        amounts[payment.payment_method_id] += payment.amount
    return {method: currency.round(amount) for method, amount in amounts.items()}


def validate_close(obj):
    keys = {'v', 'event', 'shift', 'currency', 'opening', 'expected', 'counted',
            'orders', 'signature', 'payments', 'notes', 'closed_at'}
    if isinstance(obj, dict) and 'cash_signature' in obj:
        keys.add('cash_signature')
        if not re.fullmatch('[0-9a-f]{64}', obj['cash_signature']):
            raise ValueError('Invalid cash signature')
    if not isinstance(obj, dict) or set(obj) != keys or obj['v'] != 1:
        raise ValueError('Invalid closing payload')
    for key in ('event', 'shift'):
        if not isinstance(obj[key], str) or str(uuid.UUID(obj[key])) != obj[key]:
            raise ValueError('Invalid closing identifiers')
    shift_time(obj['closed_at'])
    if (not re.fullmatch('[A-Z]{3}', obj['currency'])
            or not re.fullmatch('[0-9a-f]{64}', obj['signature'])
            or type(obj['orders']) is not int or obj['orders'] < 0
            or not isinstance(obj['notes'], str) or '\x00' in obj['notes']
            or not isinstance(obj['payments'], list) or len(obj['payments']) > 256):
        raise ValueError('Invalid closing details')
    amounts = [obj[k] for k in ('opening', 'expected', 'counted')]
    for p in obj['payments']:
        if (not isinstance(p, dict) or set(p) != {'key', 'kind', 'amount'}
                or not isinstance(p['key'], str) or not p['key'].strip()
                or p['kind'] not in ('cash', 'bank')):
            raise ValueError('Unsupported closing payment')
        amounts.append(p['amount'])
    if any(type(n) not in (int, float) or not math.isfinite(n) or not 0 <= n <= 10**10 for n in amounts):
        raise ValueError('Invalid closing amounts')
    payload = encode(obj)
    if len(payload) > 262144:
        raise ValueError('Closing payload too large')
    return payload


def capture_close(session, bank_diffs, balancing):
    """Snapshot before Odoo adds its own bank statement lines during closing."""
    currency = session.currency_id
    orders = _orders(session)
    obj = dict(v=1, event=str(uuid.uuid4()), shift=session.pilot_shift, currency=currency.name,
               opening=session.cash_register_balance_start, expected=session.cash_register_balance_end,
               counted=session.cash_register_balance_end_real, notes=session.closing_notes or '',
               closed_at=fields.Datetime.to_string(session.stop_at or fields.Datetime.now()),
               orders=len(orders), signature=_signature(orders, currency),
               payments=[dict(key=m.name, kind=m.type, amount=a)
                         for m, a in _totals(orders, currency).items()])
    message = False
    try:
        signature = verified_cash(session, str(session.config_id.id))
        if signature:
            obj['cash_signature'] = signature
        validate_close(obj)
        if balancing or any(not currency.is_zero(d) for d in bank_diffs.values()):
            message = 'Bank or accounting adjustments require manual reconciliation'
    except (ValueError, TypeError, OverflowError) as exc:
        message = str(exc)
    return dict(kind='session_close', session_id=session.id, origin=str(session.config_id.id),
                event=obj['event'], payload=encode(obj), state='review' if message else 'pending',
                message=message)


def upload_close(row, obj, send):
    session = row.session_id
    queue = row.env['pos.sync.stage']
    opening = queue.search([('kind', '=', 'session_open'), ('event', '=', obj['shift'])], limit=1)
    if (session.state != 'closed' or session.pilot_shift != obj['shift']
            or opening.session_id != session or opening.origin != row.origin
            or opening.state != 'sent' or not opening.remote_session_id):
        raise UserError('Waiting for a confirmed opening for this closed shift')
    orders = _orders(session)
    if len(orders) != obj['orders'] or _signature(orders, session.currency_id) != obj['signature']:
        raise UserError('Local orders changed after closing')
    sales = queue.search([('kind', '=', 'sale'), ('order_id', 'in', orders.ids),
                          ('origin', '=', row.origin)])
    if (len(sales) != len(orders) or any(r.state != 'sent' or not r.remote_order_id
                                       or r.sale != r.order_id.uuid for r in sales)):
        raise UserError('Waiting for every sale in the shift to be acknowledged')
    movements = queue.search([('kind', '=', 'cash'), ('session_id', '=', session.id)])
    if (cash_signature(movements) != obj.get('cash_signature')
            or any(m.state != 'sent' or not m.remote_cash_line_id
                   or m.remote_session_id != opening.remote_session_id for m in movements)):
        raise UserError('Waiting for confirmed cash movements')
    reply = send('POST', 'close', json=obj)
    if not isinstance(reply, dict) or reply.get('event') != row.event:
        raise UserError('Closing acknowledgement mismatch')
    if reply.get('status') in ('review', 'conflict'):
        raise UserError(reply.get('reason') or 'Closing conflict')
    if (reply.get('status') not in ('closed', 'duplicate')
            or type(reply.get('session_id')) is not int or reply['session_id'] != opening.remote_session_id):
        raise UserError('Waiting for central closing confirmation')
    row.write(dict(state='sent', remote_session_id=opening.remote_session_id, message=False))
    return True


def _reconcile(queue, device, session, obj):
    currency = session.currency_id
    orders = _orders(session)
    try:
        signature = verified_cash(session, device['code'], central=True)
    except ValueError as exc:
        raise InvalidSale(str(exc)) from exc
    if signature != obj.get('cash_signature'):
        raise InvalidSale('Cash movements differ between registers')
    if (currency.name != obj['currency']
            or currency.compare_amounts(session.cash_register_balance_start, obj['opening'])
            or currency.compare_amounts(session.cash_register_balance_end, obj['expected'])
            or currency.round(obj['counted']) != obj['counted']):
        raise InvalidSale('Opening cash, currency or drawer activity differs')
    if (len(orders) != obj['orders'] or any(o.state != 'paid' for o in orders)
            or _signature(orders, currency) != obj['signature']):
        raise InvalidSale('Central orders, taxes or totals differ')
    receipts = queue.search([('kind', '=', 'sale'), ('order_id', 'in', orders.ids),
                             ('origin', '=', device['code']), ('state', '=', 'received')])
    if len(receipts) != len(orders) or any(r.sale != r.order_id.uuid for r in receipts):
        raise InvalidSale('Unverified central orders')
    expected = defaultdict(float)
    for payment in obj['payments']:
        expected[match_payment(session.payment_method_ids, device, payment)] += payment['amount']
    actual = _totals(orders, currency)
    if expected.keys() != actual.keys() or any(
            currency.compare_amounts(expected[m], actual[m]) for m in actual):
        raise InvalidSale('Central payment totals differ')


def receive_close(queue, device, obj, payload):
    opening = queue.search([('kind', '=', 'session_open'), ('event', '=', obj['shift']),
                            ('state', '=', 'received'), ('origin', '=', device['code'])], limit=1)
    session = opening.session_id
    if (not session or session.config_id.id != device['config']
            or session.company_id.id != device['company'] or session.sync_source_shift != obj['shift']):
        return dict(status='conflict', reason='No matching register opening')
    session = session.with_company(session.company_id).with_context(lang='en_US')
    queue.env.cr.execute('SELECT state FROM pos_session WHERE id=%s FOR UPDATE', [session.id])
    state, = queue.env.cr.fetchone()
    old = queue.search([('event', '=', obj['event'])], limit=1)
    if old:
        if (old.kind == 'session_close' and old.session_id == session and state == 'closed'
                and old.origin == device['code'] and old.payload == payload):
            return dict(status='duplicate', session_id=session.id)
        return dict(status='conflict')
    if state != 'opened':
        return dict(status='review', reason='Central register already closing or closed')
    closed_at = shift_time(obj['closed_at'])
    # Legacy openings only have central receipt time, possibly after the entire shift.
    timed = 'opened_at' in json.loads(opening.payload)
    if timed and closed_at < session.start_at:
        return dict(status='review', reason='Closing time precedes register opening')
    try:
        with queue.env.cr.savepoint():
            _reconcile(queue, device, session, obj)
            if session.config_id.cash_control:
                if not session.post_closing_cash_details(obj['counted']).get('successful'):
                    raise InvalidSale('Odoo rejected the closing count')
                # UI calls normally have distinct request caches.
                session.invalidate_recordset()
                if session.currency_id.compare_amounts(
                        session.cash_register_difference, obj['counted'] - obj['expected']):
                    raise InvalidSale('Closing cash difference mismatch')
            elif obj['counted']:
                raise InvalidSale('Unexpected cash count without cash control')
            session.update_closing_control_state_session(obj['notes'])
            session.invalidate_recordset()
            prior_pickings = session.picking_ids
            result = session.close_session_from_ui()
            if not result.get('successful') or session.state != 'closed':
                raise InvalidSale('Odoo requires manual session review')
            if (session.move_id and session.move_id.state != 'posted') or (
                    obj['orders'] and not session.move_id):
                raise InvalidSale('Missing posted session journal entry')
            # Native closing uses stop_at for currency conversions. Finish posting first.
            if timed or closed_at >= session.start_at:
                session.stop_at = closed_at
            # Stock-at-close mode creates a shared transfer, not one per sale.
            session.invalidate_recordset(['picking_ids'])
            shared = (session.picking_ids - prior_pickings).filtered(lambda p: not p.pos_order_id)
            restore_stock_times(shared, obj['closed_at'])
            queue.create(dict(kind='session_close', event=obj['event'], origin=device['code'],
                              session_id=session.id, state='received', payload=payload))
    except InvalidSale as exc:
        return dict(status='review', reason=str(exc))
    except UserError:
        return dict(status='review', reason='Odoo rejected closing. Check central accounting setup')
    return dict(status='closed', session_id=session.id)
