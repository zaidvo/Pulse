"""Odoo 18 retail pilot. No queue access grants for ordinary users."""
import logging
import time
import os
import json
import uuid
import requests
from odoo import api, fields, models, http
from odoo.http import request
from odoo.exceptions import UserError
from .protocol import CONTACT_FIELDS, contact_values, encode, older_central_refuses, validate, validate_opening, receipt
from .posting import attributes, post_sale, tax_snapshot, rounding_rule, SessionUnavailable, InvalidSale
from .closing import capture_close, upload_close, receive_close, validate_close
from .cash import capture_cash, receive_cash, upload_cash, validate_cash
from .monitor import reason

_logger = logging.getLogger(__name__)


def role():
    return os.getenv('POS_SYNC_ROLE', 'off')


class Shift(models.Model):
    _inherit = 'pos.session'
    pilot_shift = fields.Char(copy=False, default=lambda self: str(uuid.uuid4()), readonly=True)
    sync_source_shift = fields.Char(copy=False, readonly=True)
    _sql_constraints = [
        ('sync_shift_unique', 'unique(sync_source_shift)', 'Shift already imported.'),
    ]

    def _set_opening_control_data(self, cashbox_value, notes):
        result = super()._set_opening_control_data(cashbox_value, notes)
        if (role() == 'till' and not self.rescue and self.state == 'opened'
                and str(self.config_id.id) == os.environ.get('POS_SYNC_CONFIG')):
            control = bool(self.config_id.cash_control)
            data = dict(v=1, event=self.pilot_shift, shift=self.pilot_shift,
                        opened_at=fields.Datetime.to_string(self.start_at),
                        currency=self.currency_id.name, cash_control=control,
                        cash=self.cash_register_balance_start if control else 0,
                        notes=notes or '')
            try:
                payload = validate_opening(data)
                state, message = 'pending', False
            except ValueError as exc:
                payload, state, message = encode(data), 'review', str(exc)
            self.env['pos.sync.stage'].sudo().create(dict(
                kind='session_open', session_id=self.id, origin=str(self.config_id.id),
                event=self.pilot_shift, payload=payload, state=state, message=message))
        return result

    def try_cash_in_out(self, _type, amount, reason, extras):
        native = super().try_cash_in_out
        if role() != 'till' or not any(
                str(s.config_id.id) == os.getenv('POS_SYNC_CONFIG') for s in self):
            return native(_type, amount, reason, extras)
        self.ensure_one()
        if self.rescue or _type not in ('in', 'out') or type(amount) not in (int, float):
            raise UserError('Invalid cash movement or rescue register')
        self.flush_recordset(['state'])
        self.env.cr.execute('SELECT state FROM pos_session WHERE id=%s FOR UPDATE', [self.id])
        if self.env.cr.fetchone()[0] != 'opened' or self.state != 'opened':
            raise UserError('Use the current open register for cash movements')
        session = self.sudo()
        before = session.statement_line_ids
        result = native(_type, amount, reason, extras)
        session.invalidate_recordset()
        capture_cash(session, session.statement_line_ids - before, _type, amount, reason, extras['translatedType'])
        return result

    def _validate_session(self, balancing_account=False, amount_to_balance=0, bank_payment_method_diffs=None):
        closing = None
        if (role() == 'till' and not self.rescue and self.state != 'closed'
                and str(self.config_id.id) == os.environ.get('POS_SYNC_CONFIG')):
            closing = capture_close(self.sudo().with_context(lang='en_US'), bank_payment_method_diffs or {},
                                    bool(balancing_account or amount_to_balance))
        result = super()._validate_session(balancing_account, amount_to_balance, bank_payment_method_diffs)
        if closing and self.state == 'closed':
            # Odoo may choose a different accounting day than the UTC stop time.
            snapshot = json.loads(closing['payload'])
            snapshot['accounting_date'] = str(self.sudo().move_id.date or fields.Date.context_today(self))
            closing['payload'] = encode(snapshot)
            self.env['pos.sync.stage'].sudo().create(closing)
        return result


class Queue(models.Model):
    _name = 'pos.sync.stage'
    _description = 'POS sync staging'
    _order = 'id'

    origin = fields.Char(required=True)
    event = fields.Char(required=True)
    kind = fields.Selection([('sale', 'Sale'), ('session_open', 'Register opening'),
                             ('cash', 'Cash In/Out'), ('session_close', 'Register closing')],
                            required=True, default='sale')
    sale = fields.Char()
    session_id = fields.Many2one('pos.session', readonly=True, ondelete='restrict')
    remote_session_id = fields.Integer(readonly=True)
    cash_line_id = fields.Many2one('account.bank.statement.line', readonly=True, ondelete='restrict')
    remote_cash_line_id = fields.Integer(readonly=True)
    payload = fields.Text(required=True)
    order_id = fields.Many2one('pos.order', readonly=True, ondelete='restrict')
    remote_order_id = fields.Integer(readonly=True)
    message = fields.Char(readonly=True)
    state = fields.Selection([(v,v) for v in ('pending','received','sent','review')], required=True)
    _sql_constraints = [
        ('event_unique','unique(event)','Event already recorded'),
        ('sale_unique','unique(sale)','Sale already recorded'),
        ('cash_unique', 'unique(cash_line_id)', 'Cash movement already recorded'),
        ('event_kind', "CHECK ((kind='cash' AND cash_line_id IS NOT NULL AND sale IS NULL AND session_id IS NOT NULL) OR "
                       "(cash_line_id IS NULL AND ((kind='sale' AND sale IS NOT NULL) OR "
                       "(kind IN ('session_open','session_close') AND sale IS NULL AND session_id IS NOT NULL))))",
         'A register event needs a session and a sale needs an order UUID.'),
    ]

    @api.model
    def _cron_upload(self):
        if role() == 'till':
            self._run_once()

    @api.model
    def _run_once(self, preview=False):
        if role() != 'till':
            raise UserError('Till only')
        base = os.environ['POS_SYNC_URL'].rstrip('/')
        if not base.startswith('https://'):
            raise UserError('Use HTTPS')
        with open('/run/secrets/pos_sync_key', encoding='utf8') as f:
            token = f.read().strip()
        headers = {'Authorization': 'Bearer ' + token}
        def send(method, path, **kwargs):
            res = requests.request(method, base + '/api/sync/v1/' + path,
                                   headers=headers, timeout=(3,8), allow_redirects=False, **kwargs)
            if res.status_code != 200:
                raise UserError('Sync HTTP %s' % res.status_code)
            return res.json()
        if preview:
            catalog = send('GET','bootstrap')
            self.env['ir.config_parameter'].sudo().set_param('pos_sync.preview', encode(catalog))
            return len(catalog['products'])
        sent = 0
        start = time.monotonic()
        origin = os.environ['POS_SYNC_CONFIG']
        # Serialize manual, cron and shell uploaders for this till until commit.
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(%s, %s)', [0x5053594E, int(origin)])
        if not self.env.cr.fetchone()[0]:
            return 0
        rows = self.sudo().search([('state', 'in', ('pending', 'review')),
                                   ('origin', '=', origin)], order='id asc', limit=10)
        info = None
        for row in rows:
            if time.monotonic() - start > 30:
                break
            if row.state == 'review' and row.kind == 'session_open' and _valid_opening(row.payload):
                # Openings held for checks since removed (a negative float).
                row.write(dict(state='pending', message=False))
            if row.state == 'review':
                # Retry a held or rejected sale once it passes today's checks.
                # Sales an older till held only for checks since removed are
                # released here; customer, invoice, lot and combo sales stay held.
                if (row.kind != 'sale' or not row.order_id or row.remote_order_id
                        or row.sale != row.order_id.uuid or str(row.order_id.config_id.id) != origin
                        or row.order_id.state not in ('paid', 'done')
                        or row.order_id._sync_unsupported() or not _sendable(row.payload)):
                    _logger.warning('POS sync blocked by local review row %s: %s', row.id, row.message)
                    break
                row.write(dict(state='pending', message=False))
            try:
                payload = json.loads(row.payload)
                if not isinstance(payload, dict) or payload.get('event') != row.event:
                    raise UserError('Invalid local event identity')
                if row.kind == 'sale' and payload.get('order') != row.sale:
                    raise UserError('Invalid local sale identity')
                if (row.kind != 'sale' or payload['v'] >= 3 or older_central_refuses(payload)) and info is None:
                    info = send('GET','bootstrap')
                    if not isinstance(info, dict) or info.get('protocol') != 3:
                        raise UserError('Waiting for central POS Sync upgrade to 18.0.4.0.0')
                if row.kind == 'cash' and payload['v'] == 3 and info.get('cash_label') is not True:
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.12.0.0')
                if ((row.kind == 'sale' and payload['v'] >= 4 or row.kind == 'cash' and payload['v'] in (2, 3))
                        and info.get('transaction_times') is not True):
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.11.0.0')
                if row.kind == 'sale' and payload['v'] >= 6 and info.get('cash_rounding') is not True:
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.14.0.0')
                if row.kind == 'sale' and payload['v'] >= 5 and info.get('sale_taxes') is not True:
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.13.0.0')
                if (row.kind == 'sale' and payload['v'] >= 5
                        and any(line['qty'] < 0 for line in payload['lines'])
                        and info.get('manual_refunds') is not True):
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.18.0.0')
                if (row.kind == 'sale' and any(l.get('global_discount') for l in payload['lines'])
                        and info.get('global_discount') is not True):
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.19.0.0')
                if 'salesperson' in payload and info.get('salesperson') is not True:
                    raise UserError('Waiting for central upgrade: install Salesperson Sync')
                if ('accounting_date' in payload or any('scheduled' in p for p in payload.get('stock_times', []))) and info.get('original_dates') is not True:
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.15.0.0')
                if ((row.kind == 'sale' and payload['v'] >= 3 and payload['total'] == 0)
                        or (row.kind == 'session_close' and payload['expected'] < 0)):
                    if info.get('free_sales_and_negative_expected') is not True:
                        raise UserError('Waiting for central POS Sync upgrade to 18.0.16.0.0')
                if row.kind == 'cash':
                    if info.get('cash_move') is not True:
                        raise UserError('Waiting for central POS Sync upgrade to 18.0.8.0.0')
                    if (row.session_id.currency_id.round(payload['amount']) != payload['amount']
                            and info.get('negative_opening') is not True):
                        raise UserError('Waiting for central POS Sync upgrade to 18.0.23.0.0')
                    upload_cash(row, payload, send)
                    continue
                if row.kind == 'sale' and older_central_refuses(payload) and info.get('exact_sale') is not True:
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.22.0.0')
                if row.kind == 'session_close' and payload['opening'] < 0 and info.get('negative_opening') is not True:
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.23.0.0')
                if (row.kind == 'session_close' and ('bank_diffs' in payload or payload['counted'] < 0)
                        and info.get('exact_copy') is not True):
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.21.0.0')
                if row.kind == 'session_close':
                    if info.get('session_close') is not True:
                        raise UserError('Waiting for central POS Sync upgrade to 18.0.7.0.0')
                    upload_close(row, payload, send)
                    continue
                if row.kind == 'session_open':
                    if payload['cash'] < 0 and info.get('negative_opening') is not True:
                        raise UserError('Waiting for central POS Sync upgrade to 18.0.23.0.0')
                    if 'opened_at' in payload and info.get('session_times') is not True:
                        raise UserError('Waiting for central POS Sync upgrade to 18.0.9.0.0')
                    if info.get('session_open') is not True:
                        raise UserError('Waiting for central POS Sync upgrade to 18.0.6.0.0')
                    result = send('POST', 'open', json=payload)
                    if not isinstance(result, dict) or result.get('event') != row.event:
                        raise UserError('Opening acknowledgement mismatch')
                    remote = result.get('session_id')
                    if result.get('status') in ('opened', 'duplicate') and type(remote) is int and remote > 0:
                        row.write(dict(state='sent', remote_session_id=remote, message=False))
                        continue
                    if result.get('status') in ('review', 'conflict'):
                        raise UserError(result.get('reason') or 'Opening conflict')
                    raise UserError('Waiting for the previous central register to close')
                opening = self.sudo().search([('event', '=', payload['shift']),
                                              ('kind', '=', 'session_open')], limit=1)
                if opening and opening.state != 'sent':
                    raise UserError('Register opening needs confirmation or review')
                if 'pos_reference' in payload and not (info and info.get('pos_reference') is True):
                    raise UserError('Waiting for central POS Sync upgrade to 18.0.5.0.0')
                result = send('POST','push',json=payload)
                if not isinstance(result, dict) or result.get('event') != row.event:
                    raise UserError('Receipt mismatch')
                status = result.get('status')
                if status in ('posted','duplicate') and type(result.get('order_id')) is int and result['order_id'] > 0:
                    row.write(dict(state='sent', remote_order_id=result['order_id'], message=False))
                    sent += 1
                elif status in ('conflict','review'):
                    raise UserError(result.get('reason') or status)
                else:
                    raise UserError('Central session unavailable or receipt incomplete')
            except (requests.RequestException, ValueError, KeyError, UserError) as exc:
                row.message = str(exc) if isinstance(exc, UserError) else 'Transport or response error'
                self.env['pos.sync.activity']._record('Sales', f'Event #{row.id} · {reason(row.message)}')
                _logger.warning('POS sync pending for queue row %s: %s', row.id, row.message)
                break
        return sent

    @api.model
    def _sync_features(self):
        """Extra abilities central announces to tills. Addons extend this."""
        return {}

    def _sale_received(self, sale):
        """Hook on central, inside the transaction that posted the sale."""

    @api.model
    def _receive_opening(self, device, obj):
        payload = validate_opening(obj)
        config = self.env['pos.config'].browse(device['config']).exists()
        if not config or not config.active or config.company_id.id != device['company']:
            return dict(status='review', reason='Invalid central register configuration')
        config = config.with_company(config.company_id)
        sessions = config.env['pos.session']
        # Existing open registers, even unbound ones, must never be overwritten.
        self.env.cr.execute('SELECT id FROM pos_config WHERE id=%s FOR UPDATE', [config.id])
        old = self.search([('event', '=', obj['event'])], limit=1)
        if old:
            if (old.kind != 'session_open' or old.origin != device['code']
                    or old.payload != payload or old.session_id.config_id != config):
                return dict(status='conflict')
            return dict(status='duplicate', session_id=old.session_id.id)
        if sessions.search_count([('sync_source_shift', '=', obj['shift'])]):
            return dict(status='conflict')
        if sessions.search_count([('config_id', '=', config.id), ('state', '!=', 'closed')]):
            return dict(status='retry')
        if (config.currency_id.name != obj['currency']
                or bool(config.cash_control) != obj['cash_control']
                or config.currency_id.round(obj['cash']) != obj['cash']):
            return dict(status='review', reason='Check currency, amount and cash control')
        with self.env.cr.savepoint():
            session = sessions.create(dict(config_id=config.id, user_id=self.env.uid,
                                           sync_source_shift=obj['shift']))
            session.set_opening_control(obj['cash'], obj['notes'])
            if 'opened_at' in obj:
                # Native opening sets start_at to now. Keep Odoo's lock-date checks.
                session.start_at = obj['opened_at']
            if (session.state != 'opened' or
                    config.currency_id.compare_amounts(session.cash_register_balance_start, obj['cash'])):
                raise UserError('Central register did not open with expected balance')
            self.create(dict(kind='session_open', origin=device['code'], event=obj['event'],
                             payload=payload, state='received', session_id=session.id))
        return dict(status='opened', session_id=session.id)

    @api.model
    def _receive(self, device, obj, payload):
        old = self.search(['|', ('event', '=', obj['event']),
                           ('sale', '=', obj['order'])], limit=1)
        if old:
            if old.origin != device['code'] or receipt(old.payload, payload) != 'duplicate':
                return dict(status='conflict')
            if not old.order_id:
                return dict(status='review', reason='Legacy staging row needs reconciliation')
            if old.order_id.state not in ('paid', 'done', 'invoiced'):
                return dict(status='review', reason='Central order no longer paid')
            return dict(status='duplicate', order_id=old.order_id.id)
        try:
            with self.env.cr.savepoint():
                row = self.create(dict(origin=device['code'], event=obj['event'],
                                       sale=obj['order'], payload=payload, state='received'))
                order = post_sale(self.with_context(lang='en_US').env, device, obj)
                row.order_id = order
                row._sale_received(obj)
        except SessionUnavailable:
            return dict(status='retry')
        except InvalidSale as exc:
            return dict(status='review', reason=str(exc))
        return dict(status='posted', order_id=order.id)


class Order(models.Model):
    _inherit = 'pos.order'

    @api.model
    def sync_from_ui(self, orders):
        result = super().sync_from_ui(orders)
        if role() != 'till':
            return result
        queue = self.env['pos.sync.stage'].sudo()
        keys = [x.get('uuid') for x in orders if x.get('uuid')]
        config = int(os.environ['POS_SYNC_CONFIG'])
        for o in self.search([('uuid','in',keys),('config_id','=',config),
                              ('state','in',['paid','done','invoiced'])]):
            if queue.search_count([('sale','=',o.uuid)]):
                continue
            o._queue_sale()
        return result

    def _sync_unsupported(self):
        self.ensure_one()
        return bool(self.to_invoice or self.fiscal_position_id or self.partner_id
                    or self.lines.refunded_orderline_id or self.lines.pack_lot_ids or self.lines.combo_parent_id
                    or self.lines.custom_attribute_value_ids)

    def _sync_extra(self):
        """Optional sale details added by addons. Each needs a protocol check."""
        self.ensure_one()
        return {}

    def _queue_sale(self, previous=None):
        self.ensure_one()
        o = self.with_context(lang='en_US')
        queue = self.env['pos.sync.stage'].sudo()
        config = o.config_id.id
        if previous and (previous.state != 'review' or previous.message != 'Unsupported sale'
                         or previous.order_id.id != o.id or previous.sale != o.uuid
                         or previous.remote_order_id or previous.origin != str(config)):
            raise UserError('Only a locally rejected sale can be rebuilt')
        done = o.sudo().picking_ids.filtered(lambda p: p.state == 'done')
        stamp = fields.Datetime.to_string
        # Product IDs are database-local. Refer to a matching outgoing sale line.
        indexes = {}
        for index, line in enumerate(o.lines):
            indexes.setdefault(line.product_id.id, index)
        stock_times = []
        for pick in done.sorted('id'):
            moves = [dict(product_line=indexes.get(m.product_id.id, -1), move=stamp(m.date),
                          lines=[stamp(l.date) for l in m.move_line_ids.sorted('id')])
                     for m in pick.move_ids.sorted('id') if m.state == 'done']
            stock_times.append(dict(transfer=stamp(pick.date_done), scheduled=stamp(pick.scheduled_date), moves=moves))
        obj = dict(v=5,event=previous.event if previous else str(uuid.uuid4()),order=o.uuid,shift=o.session_id.pilot_shift,
                   stock_times=stock_times, amount_return=o.amount_return,
                   sold_utc=fields.Datetime.to_string(o.date_order),currency=o.currency_id.name,
                   total=o.amount_total,rounding=0,
                   lines=[dict(key=l.product_id.default_code or '',barcode=l.product_id.barcode or '',
                               name=l.product_id.name,
                               variant=attributes(l.product_id.product_template_attribute_value_ids),
                               options=attributes(l.attribute_value_ids),
                               qty=l.qty,unit=l.price_unit,
                               subtotal=l.price_subtotal,
                               tax_amount=o.currency_id.round(l.price_subtotal_incl - l.price_subtotal),
                               taxes=[tax_snapshot(t) for t in l.with_context(active_test=False).tax_ids],
                               discount=l.discount,amount=l.price_subtotal_incl) for l in o.lines],
                   payments=[dict(key=p.payment_method_id.with_context(lang='en_US').name,
                                  kind=p.payment_method_id.type,
                                  paid_utc=stamp(p.payment_date),
                                  amount=p.amount) for p in o.payment_ids.sorted('id')])
        # Odoo's order-wide discount is the register's discount product at a
        # negative price. Only that product may carry one.
        special = (o.config_id.discount_product_id
                   if 'discount_product_id' in o.config_id._fields else o.env['product.product'])
        for line, data in zip(o.lines, obj['lines']):
            if special and line.product_id == special:
                data['global_discount'] = True
        if o.config_id.cash_rounding:
            obj.update(v=6, rounding_rule=rounding_rule(o.config_id),
                       rounding=o.currency_id.round(sum(o.payment_ids.mapped('amount'))
                                                   - sum(o.lines.mapped('price_subtotal_incl'))))
        if o.pos_reference:
            obj['pos_reference'] = o.pos_reference
        # Optional Customer Info (pos_cashier_restrictions), only when filled.
        obj.update(contact_values(o, o._fields))
        extra = o._sync_extra()
        obj.update(extra)
        state = 'review' if o._sync_unsupported() or not _sendable(encode(obj)) else 'pending'
        if previous:
            old = json.loads(previous.payload)
            base = dict(obj, v=2, lines=[{k:v for k,v in line.items() if k not in ('name','variant','options','subtotal','tax_amount','taxes','global_discount')}
                                         for line in obj['lines']])
            base.pop('pos_reference', None)
            for key in (*CONTACT_FIELDS, *extra):
                base.pop(key, None)
            base.pop('stock_times')
            base.pop('amount_return')
            base.pop('rounding_rule', None)
            payments = obj['payments']
            base['payments'] = [{k: v for k, v in p.items() if k != 'paid_utc'} for p in payments]
            # Odoo can return persisted split payments in a different order.
            # Compare every entry, including duplicates, then preserve checkout order.
            if (sorted(old['payments'], key=encode) != sorted(base['payments'], key=encode)
                    or old != dict(base, payments=old['payments']) or state != 'pending'
                    or o.state not in ('paid','done','invoiced')):
                raise UserError('Order changed or still unsupported')
            obj['payments'] = []
            for original in old['payments']:
                index = base['payments'].index(original)
                base['payments'].pop(index)
                obj['payments'].append(payments.pop(index))
            return previous.write(dict(payload=encode(obj),state=state,message=False))
        return queue.create(dict(origin=str(config),event=obj['event'],sale=o.uuid,
                          payload=encode(obj),state=state,order_id=o.id,
                          message='Unsupported sale' if state == 'review' else False))


def _valid_opening(payload):
    try:
        return bool(validate_opening(json.loads(payload)))
    except (ValueError, TypeError, KeyError, OverflowError):
        return False


def _sendable(payload):
    """Whether a stored sale payload passes the checks central applies on receipt."""
    try:
        return len(payload) <= 262144 and bool(validate(json.loads(payload)))
    except (ValueError, TypeError, KeyError, OverflowError):
        return False


class Sync(http.Controller):
    def _device(self):
        from werkzeug.exceptions import Forbidden
        if role() != 'central' or not request.httprequest.headers.get('Authorization','').startswith('Bearer '):
            raise Forbidden()
        devices = json.loads(os.environ.get('POS_SYNC_DEVICES','{}'))
        device = devices.get(str(request.env.uid))
        if not device or request.env.user.company_id.id != device['company']:
            raise Forbidden()
        return device

    @http.route('/api/sync/v1/open', type='http', auth='bearer', methods=['POST'], csrf=False)
    def open_register(self, **kwargs):
        device = self._device()
        raw = request.httprequest
        if raw.mimetype != 'application/json' or not 0 < (raw.content_length or 0) <= 262144:
            return request.make_json_response({'error': 'invalid size or type'}, status=400)
        obj = request.get_json_data()
        try:
            validate_opening(obj)
        except (ValueError, TypeError, OverflowError):
            return request.make_json_response({'error': 'invalid opening'}, status=400)
        try:
            result = request.env['pos.sync.stage'].sudo()._receive_opening(device, obj)
        except UserError:
            result = dict(status='review', reason='Odoo rejected opening. Check register and lock dates')
        return request.make_json_response(dict(event=obj['event'], **result))

    @http.route('/api/sync/v1/cash', type='http', auth='bearer', methods=['POST'], csrf=False)
    def cash_move(self, **kwargs):
        device = self._device()
        raw = request.httprequest
        if raw.mimetype != 'application/json' or not 0 < (raw.content_length or 0) <= 262144:
            return request.make_json_response({'error': 'invalid size or type'}, status=400)
        obj = request.get_json_data()
        try:
            payload = validate_cash(obj)
        except (ValueError, TypeError, OverflowError):
            return request.make_json_response({'error': 'invalid cash movement'}, status=400)
        result = receive_cash(request.env['pos.sync.stage'].sudo(), device, obj, payload)
        return request.make_json_response(dict(event=obj['event'], **result))

    @http.route('/api/sync/v1/close', type='http', auth='bearer', methods=['POST'], csrf=False)
    def close_register(self, **kwargs):
        device = self._device()
        raw = request.httprequest
        if raw.mimetype != 'application/json' or not 0 < (raw.content_length or 0) <= 262144:
            return request.make_json_response({'error': 'invalid size or type'}, status=400)
        obj = request.get_json_data()
        try:
            payload = validate_close(obj)
        except (ValueError, TypeError, OverflowError):
            return request.make_json_response({'error': 'invalid closing'}, status=400)
        result = receive_close(request.env['pos.sync.stage'].sudo(), device, obj, payload)
        return request.make_json_response(dict(event=obj['event'], **result))

    @http.route('/api/sync/v1/push',type='http',auth='bearer',methods=['POST'],csrf=False)
    def push(self, **kwargs):
        device = self._device()
        raw = request.httprequest
        if raw.mimetype != 'application/json' or not 0 < (raw.content_length or 0) <= 262144:
            return request.make_json_response({'error':'invalid size or type'},status=400)
        obj = request.get_json_data()
        try:
            payload = validate(obj)
        except (ValueError,TypeError,OverflowError):
            return request.make_json_response({'error':'invalid payload'},status=400)
        q = request.env['pos.sync.stage'].sudo()
        return request.make_json_response(dict(event=obj['event'], **q._receive(device, obj, payload)))

    @http.route('/api/sync/v1/bootstrap',type='http',auth='bearer',methods=['GET'])
    def bootstrap(self, **kwargs):
        device = self._device()
        items = request.env['product.product'].sudo().search([
            ('company_id','in',[False,device['company']]),('available_in_pos','=',True),
            ('default_code','in',device.get('skus', []))])
        return request.make_json_response({**request.env['pos.sync.stage'].sudo()._sync_features(),
                                          'protocol':3,'exact_copy':True,'exact_sale':True,'negative_opening':True,'global_discount':True,'manual_refunds':True,'free_sales_and_negative_expected':True,
                                          'original_dates':True,'pos_reference':True,'session_open':True,'sale_taxes':True,'cash_rounding':True,
                                          'cash_label':True,'transaction_times':True,'session_times':True,'session_close':True,'cash_move':True,'products':[
            dict(key=p.default_code,name=p.name,price=p.lst_price) for p in items
        ]},headers=[('Cache-Control','no-store')])
