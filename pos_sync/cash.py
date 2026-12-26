"""Sync only explicit till cash movements, never settlement lines."""
import hashlib
import json
import math
import re
from uuid import UUID, uuid5

from odoo import fields, models
from odoo.exceptions import UserError

from .protocol import encode, shift_time


class CashStatementLine(models.Model):
    _inherit = 'account.bank.statement.line'

    pos_sync_moved_at = fields.Datetime(string='Original POS Cash Time', readonly=True, copy=False)


# An RPC caller cannot supply this Python object as an extras key.
_SOURCE_TIME = object()


class CashSession(models.Model):
    _inherit = 'pos.session'

    def _prepare_account_bank_statement_line_vals(self, session, sign, amount, reason, extras):
        vals = super()._prepare_account_bank_statement_line_vals(session, sign, amount, reason, extras)
        if _SOURCE_TIME in extras:
            moved_at, business_date = extras[_SOURCE_TIME]
            vals.update(pos_sync_moved_at=moved_at, date=business_date)
        return vals


def movement_id(shift, source_line):
    return str(uuid5(UUID(shift), 'cash/%s' % source_line))


def validate_cash(obj):
    keys = {'v', 'event', 'shift', 'source_line', 'direction', 'amount', 'currency', 'reason', 'moved_at'}
    if isinstance(obj, dict) and obj.get('v') == 3:
        keys.add('label')
        label = obj.get('label')
        if not isinstance(label, str) or not label.strip() or len(label) > 128 or not label.isprintable():
            raise ValueError('Invalid cash label')
    if isinstance(obj, dict) and obj.get('v') in (2, 3):
        keys.add('business_date')
        day = obj.get('business_date')
        if not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
            raise ValueError('Invalid cash business date')
        if abs((fields.Date.to_date(day) - shift_time(obj.get('moved_at')).date()).days) > 1:
            raise ValueError('Cash business date differs from movement time')
    if not isinstance(obj, dict) or set(obj) != keys or obj['v'] not in (1, 2, 3):
        raise ValueError('Invalid cash payload')
    shift_time(obj['moved_at'])
    if (not isinstance(obj['shift'], str) or str(UUID(obj['shift'])) != obj['shift']
            or type(obj['source_line']) is not int or obj['source_line'] <= 0
            or obj['event'] != movement_id(obj['shift'], obj['source_line'])
            or obj['direction'] not in ('in', 'out')
            or type(obj['amount']) not in (int, float) or not math.isfinite(obj['amount'])
            or not 0 < obj['amount'] <= 10**10 or not re.fullmatch('[A-Z]{3}', obj['currency'])
            or not isinstance(obj['reason'], str) or '\x00' in obj['reason']):
        raise ValueError('Invalid cash movement')
    payload = encode(obj)
    if len(payload) > 262144:
        raise ValueError('Cash payload too large')
    return payload


def matches(session, line, obj):
    amount = obj['amount'] if obj['direction'] == 'in' else -obj['amount']
    return (len(line) == 1 and line.pos_session_id == session
            and line.journal_id == session.cash_journal_id and line.move_id.state == 'posted'
            and session.currency_id.name == obj['currency']
            and not session.currency_id.compare_amounts(line.amount, amount)
            and (line.payment_ref == '-'.join([session.name, obj['label'], obj['reason']])
                 if 'label' in obj else (line.payment_ref or '').endswith('-' + obj['reason'])))


def capture_cash(session, line, direction, amount, reason, label):
    if len(line) != 1:
        raise UserError('Could not identify the cash movement')
    # Send exactly what Odoo booked: the amount as stored (Odoo keeps typed
    # decimals such as 12.345), and a negative Cash Out puts money in.
    booked = line.amount
    direction, amount = ('in' if booked > 0 else 'out'), abs(booked)
    obj = dict(v=3, label=label, shift=session.pilot_shift, source_line=line.id,
               business_date=fields.Date.to_string(line.date),
               event=movement_id(session.pilot_shift, line.id), currency=session.currency_id.name,
               amount=amount, direction=direction, reason=reason,
               moved_at=fields.Datetime.to_string(line.create_date))
    try:
        payload = validate_cash(obj)
    except (ValueError, OverflowError, TypeError) as exc:
        raise UserError('Invalid cash movement') from exc
    if not matches(session, line, obj):
        raise UserError('Cash statement differs from requested movement')
    session.env['pos.sync.stage'].create(dict(
        kind='cash', event=obj['event'], origin=str(session.config_id.id), state='pending',
        session_id=session.id, cash_line_id=line.id, payload=payload))


def upload_cash(row, obj, send):
    opening = row.env['pos.sync.stage'].search([
        ('kind', '=', 'session_open'), ('event', '=', obj['shift']), ('origin', '=', row.origin),
        ('session_id', '=', row.session_id.id), ('state', '=', 'sent')], limit=1)
    if not opening.remote_session_id or row.session_id.pilot_shift != obj['shift']:
        raise UserError('Waiting for confirmed register opening')
    if (row.event != obj['event'] or row.cash_line_id.id != obj['source_line']
            or not matches(row.session_id, row.cash_line_id, obj)):
        raise UserError('Local cash movement changed')
    reply = send('POST', 'cash', json=obj)
    if not isinstance(reply, dict) or reply.get('event') != row.event:
        raise UserError('Cash acknowledgement mismatch')
    if reply.get('status') in ('review', 'conflict'):
        raise UserError(reply.get('reason') or 'Cash movement conflict')
    remote = reply.get('line_id')
    if (reply.get('status') not in ('posted', 'duplicate') or type(remote) is not int or remote <= 0
            or type(reply.get('session_id')) is not int or reply['session_id'] != opening.remote_session_id):
        raise UserError('Waiting for cash confirmation')
    row.write(dict(state='sent', remote_session_id=opening.remote_session_id,
                   remote_cash_line_id=remote, message=False))
    return True


def receive_cash(queue, device, obj, payload):
    opening = queue.search([('kind', '=', 'session_open'), ('event', '=', obj['shift']),
                            ('origin', '=', device['code']), ('state', '=', 'received')], limit=1)
    session = opening.session_id
    if (not session or session.sync_source_shift != obj['shift']
            or session.config_id.id != device['config'] or session.company_id.id != device['company']):
        return dict(status='conflict', reason='No matching opening for cash movement')
    session = session.with_company(session.company_id)
    session.flush_recordset(['state'])
    queue.env.cr.execute('SELECT state FROM pos_session WHERE id=%s FOR UPDATE', [session.id])
    state, = queue.env.cr.fetchone()
    old = queue.search([('event', '=', obj['event'])], limit=1)
    if old:
        if (old.kind == 'cash' and old.origin == device['code'] and old.session_id == session
                and old.payload == payload and matches(session, old.cash_line_id, obj)):
            return dict(status='duplicate', session_id=session.id, line_id=old.cash_line_id.id)
        return dict(status='conflict')
    if state != 'opened' or not session.cash_journal_id or session.currency_id.name != obj['currency']:
        return dict(status='review', reason='Check register state, cash journal and currency')
    try:
        with queue.env.cr.savepoint():
            before = session.statement_line_ids
            label = obj.get('label', 'Cash In' if obj['direction'] == 'in' else 'Cash Out')
            moved_at = shift_time(obj['moved_at'])
            day = (fields.Date.to_date(obj['business_date']) if 'business_date' in obj
                   else fields.Datetime.context_timestamp(session, moved_at).date())
            if session.company_id._get_violated_lock_dates(day, False, session.cash_journal_id):
                raise UserError('Cash date is locked')
            extras = {'translatedType': label, _SOURCE_TIME: (moved_at, day)}
            session.try_cash_in_out(obj['direction'], obj['amount'], obj['reason'], extras)
            session.invalidate_recordset()
            line = session.statement_line_ids - before
            if not matches(session, line, obj) or line.date != day or line.pos_sync_moved_at != moved_at:
                raise UserError('Cash statement mismatch')
            queue.create(dict(kind='cash', origin=device['code'], event=obj['event'], payload=payload,
                              state='received', session_id=session.id, cash_line_id=line.id))
    except UserError:
        return dict(status='review', reason='Check central cash movement and accounting setup')
    return dict(status='posted', session_id=session.id, line_id=line.id)


def cash_signature(rows):
    if not rows:
        return None
    return hashlib.sha256(encode(sorted(rows.mapped('payload'))).encode()).hexdigest()


def verified_cash(session, origin, central=False):
    """Before closing, every statement line must have a matching sync receipt."""
    rows = session.env['pos.sync.stage'].sudo().search([('kind', '=', 'cash'), ('session_id', '=', session.id)])
    if set(rows.cash_line_id.ids) != set(session.statement_line_ids.ids):
        raise ValueError('Untracked cash movement')
    for row in rows:
        obj = json.loads(row.payload)
        if (row.origin != origin or (central and row.state != 'received')
                or obj['shift'] != (session.sync_source_shift if central else session.pilot_shift)
                or not matches(session, row.cash_line_id, obj)):
            raise ValueError('Cash movement differs from its receipt')
    return cash_signature(rows)
