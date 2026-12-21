"""Central -> Till change log, negative stock alerts, retry queue, serializer, and pull engine."""
from datetime import timedelta
import json
import logging
import os
import time
import uuid

import requests
from odoo import Command, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Exponential retry backoff in minutes: 1m -> 2m -> 5m -> 15m -> 30m
RETRY_BACKOFF_MINUTES = (1, 2, 5, 15, 30)
MAX_RETRIES = len(RETRY_BACKOFF_MINUTES)

# Dependency order for applying changes on Till
MODEL_ORDER = {
    'pos.category': 10,
    'product.attribute': 20,
    'product.attribute.value': 30,
    'product.template': 40,
    'stock.quant': 50,
}


def sync_role():
    return os.getenv('POS_SYNC_ROLE', 'off')


def _ensure_uuid(record):
    """Ensure a record has a persisted sync_uuid and return it."""
    if not record.sync_uuid:
        val = str(uuid.uuid4())
        record.sudo().with_context(central_to_till_applying=True, central_to_till_skip_log=True).write({
            'sync_uuid': val,
        })
        return val
    return record.sync_uuid


def _variant_signature(ptavs):
    """Stable signature of a variant's attribute values: [['Size', 'M'], ...]."""
    return sorted(
        [[v.attribute_id.name, v.name] for v in ptavs.with_context(lang='en_US')]
    )


class CentralStockAlert(models.Model):
    _name = 'central.stock.alert'
    _description = 'Central Negative Stock Alert'
    _order = 'id desc'

    product_id = fields.Many2one('product.product', required=True, ondelete='cascade')
    location_id = fields.Many2one('stock.location', required=True, ondelete='cascade')
    quantity = fields.Float(required=True)
    origin_device = fields.Char(string='Triggering Till / Source', default='Central')
    state = fields.Selection(
        [('open', 'Open'), ('resolved', 'Resolved')],
        default='open',
        required=True,
    )
    note = fields.Char()


class CentralSyncError(models.Model):
    _name = 'central.sync.error'
    _description = 'Till Failed Sync Item & Retry Queue'
    _order = 'id desc'

    version = fields.Integer(string='Change Version', index=True)
    model_name = fields.Char(required=True, index=True)
    operation = fields.Char(default='upsert')
    record_uuid = fields.Char(required=True, index=True)
    payload_json = fields.Text(required=True)
    state = fields.Selection(
        [('pending', 'Pending Retry'), ('failed', 'Failed (Max Retries)'), ('resolved', 'Resolved')],
        default='pending',
        required=True,
        index=True,
    )
    retry_count = fields.Integer(default=0)
    next_retry_at = fields.Datetime(index=True)
    last_error = fields.Text()

    @api.model
    def _record_failure(self, item, error_msg):
        """Record or update a failed change item with exponential backoff."""
        existing = self.sudo().search([
            ('model_name', '=', item.get('model')),
            ('record_uuid', '=', item.get('sync_uuid')),
            ('state', 'in', ('pending', 'failed')),
        ], limit=1)
        now = fields.Datetime.now()
        if existing:
            retries = existing.retry_count + 1
            if retries >= MAX_RETRIES:
                existing.write({
                    'version': item.get('version', existing.version),
                    'operation': item.get('operation', existing.operation),
                    'payload_json': json.dumps(item),
                    'retry_count': retries,
                    'state': 'failed',
                    'next_retry_at': False,
                    'last_error': str(error_msg)[:2000],
                })
            else:
                delay = RETRY_BACKOFF_MINUTES[min(retries - 1, len(RETRY_BACKOFF_MINUTES) - 1)]
                existing.write({
                    'version': item.get('version', existing.version),
                    'operation': item.get('operation', existing.operation),
                    'payload_json': json.dumps(item),
                    'retry_count': retries,
                    'state': 'pending',
                    'next_retry_at': now + timedelta(minutes=delay),
                    'last_error': str(error_msg)[:2000],
                })
            return existing

        return self.sudo().create({
            'version': item.get('version', 0),
            'model_name': item.get('model') or 'unknown',
            'operation': item.get('operation') or 'upsert',
            'record_uuid': item.get('sync_uuid') or '',
            'payload_json': json.dumps(item),
            'state': 'pending',
            'retry_count': 1,
            'next_retry_at': now + timedelta(minutes=RETRY_BACKOFF_MINUTES[0]),
            'last_error': str(error_msg)[:2000],
        })

    def _attempt_apply(self):
        """Try to re-apply one queued error row inside a savepoint."""
        self.ensure_one()
        item = json.loads(self.payload_json)
        ctx_change = self.env['central.sync.change'].sudo().with_context(central_to_till_applying=True)
        try:
            with self.env.cr.savepoint():
                ctx_change._apply_change(item)
            self.sudo().write({'state': 'resolved', 'next_retry_at': False, 'last_error': False})
            return True
        except Exception as exc:
            _logger.warning('Central->Till retry failed for error #%s (%s %s): %s',
                            self.id, self.model_name, self.record_uuid, exc)
            self._record_failure(item, f'{type(exc).__name__}: {exc}')
            return False

    def action_retry_now(self):
        """Manual UI button to retry selected failed/pending sync items immediately."""
        resolved = 0
        failed = 0
        for rec in self.sudo():
            if rec.state == 'resolved':
                continue
            if rec._attempt_apply():
                resolved += 1
            else:
                failed += 1
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Sync Retry Complete',
                'message': f'Resolved: {resolved}, Still failing: {failed}.',
                'type': 'success' if failed == 0 else 'warning',
                'sticky': False,
            },
        }


class CentralSyncChange(models.Model):
    _name = 'central.sync.change'
    _description = 'Central to Till Master Data & Stock Change Log'
    _order = 'id desc'

    model_name = fields.Selection(
        [
            ('pos.category', 'POS Category'),
            ('product.attribute', 'Product Attribute'),
            ('product.attribute.value', 'Product Attribute Value'),
            ('product.template', 'Product Template'),
            ('stock.quant', 'Stock On Hand'),
        ],
        required=True,
        index=True,
    )
    operation = fields.Selection(
        [('upsert', 'Upsert'), ('delete', 'Delete')],
        default='upsert',
        required=True,
    )
    record_uuid = fields.Char(required=True, index=True)
    res_id = fields.Integer(index=True)
    company_id = fields.Many2one('res.company', index=True)
    location_id = fields.Many2one('stock.location', index=True)

    @api.model
    def _log_change(self, model_name, record_uuid, res_id=0, operation='upsert',
                    company_id=False, location_id=False):
        if sync_role() != 'central':
            return
        if self.env.context.get('install_mode') or self.env.context.get('central_to_till_skip_log'):
            return
        if not record_uuid:
            return
        self.sudo().create({
            'model_name': model_name,
            'operation': operation,
            'record_uuid': record_uuid,
            'res_id': res_id or 0,
            'company_id': company_id or False,
            'location_id': location_id or False,
        })

    @api.model
    def action_queue_full_stock_refresh(self):
        """Queue a stock snapshot entry for every active POS product on Central."""
        if sync_role() != 'central':
            raise UserError('Full Stock Refresh can only be triggered on Central.')
        products = self.env['product.product'].sudo().search([
            ('active', '=', True),
            ('available_in_pos', '=', True),
            ('sale_ok', '=', True),
            ('company_id', 'in', [False, self.env.company.id]),
        ])
        count = 0
        for prod in products:
            self._log_change(
                'stock.quant',
                _ensure_uuid(prod),
                res_id=prod.id,
                company_id=prod.company_id.id if prod.company_id else False,
            )
            count += 1
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Full Stock Refresh Queued',
                'message': (
                    f'Queued on-hand stock for {count} POS products in the Sync Change Log. '
                    'Tills will pull the latest stock on their next 1-minute sync.'
                ),
                'type': 'success',
                'sticky': False,
            },
        }

    # ------------------------------------------------------------------
    # CENTRAL: Serialize changes for a requesting Till
    # ------------------------------------------------------------------

    @api.model
    def _serialize_pos_category(self, cat):
        return {
            'sync_uuid': _ensure_uuid(cat),
            'name': cat.name,
            'sequence': cat.sequence,
            'parent_sync_uuid': _ensure_uuid(cat.parent_id) if cat.parent_id else False,
            'parent_name': cat.parent_id.name if cat.parent_id else False,
        }

    @api.model
    def _serialize_attribute(self, attr):
        return {
            'sync_uuid': _ensure_uuid(attr),
            'name': attr.name,
            'create_variant': attr.create_variant,
            'display_type': attr.display_type,
            'sequence': attr.sequence,
        }

    @api.model
    def _serialize_attribute_value(self, val):
        return {
            'sync_uuid': _ensure_uuid(val),
            'name': val.name,
            'sequence': val.sequence,
            'attribute_sync_uuid': _ensure_uuid(val.attribute_id),
            'attribute_name': val.attribute_id.name,
        }

    @api.model
    def _serialize_tax(self, tax):
        price_inc = False
        if hasattr(tax, 'price_include_override'):
            price_inc = tax.price_include_override == 'tax_included'
        elif hasattr(tax, 'price_include'):
            price_inc = bool(tax.price_include)
        return {
            'name': tax.name,
            'amount': tax.amount,
            'amount_type': tax.amount_type,
            'type_tax_use': tax.type_tax_use,
            'price_include': price_inc,
        }

    @api.model
    def _serialize_product_template(self, tmpl, company, shop_location):
        tmpl = tmpl.with_company(company).with_context(active_test=False)
        taxes = tmpl.taxes_id.filtered(lambda t: t.company_id == company)
        pos_cats = []
        for c in tmpl.pos_categ_ids:
            pos_cats.append({
                'sync_uuid': _ensure_uuid(c),
                'name': c.name,
            })

        attr_lines = []
        for line in tmpl.attribute_line_ids:
            attr = line.attribute_id
            attr_lines.append({
                'attr_sync_uuid': _ensure_uuid(attr),
                'attr_name': attr.name,
                'create_variant': attr.create_variant,
                'display_type': attr.display_type,
                'values': [
                    {
                        'val_sync_uuid': _ensure_uuid(v),
                        'name': v.name,
                    }
                    for v in line.value_ids
                ],
            })

        # Map price_extra per (attr_name, val_name)
        price_extras = {}
        for ptav in tmpl.attribute_line_ids.product_template_value_ids:
            if ptav.price_extra:
                key = f"{ptav.attribute_id.name}::{ptav.name}"
                price_extras[key] = ptav.price_extra

        variants = []
        for var in tmpl.product_variant_ids.with_context(active_test=False):
            qty = (
                var.with_context(location=shop_location.id).qty_available
                if shop_location
                else var.qty_available
            )
            variants.append({
                'sync_uuid': _ensure_uuid(var),
                'default_code': var.default_code or False,
                'barcode': var.barcode or False,
                'active': bool(var.active),
                'signature': _variant_signature(var.product_template_attribute_value_ids),
                'qty_available': float(qty),
            })

        img = tmpl.image_512
        if isinstance(img, bytes):
            img = img.decode('ascii')

        return {
            'sync_uuid': _ensure_uuid(tmpl),
            'name': tmpl.name,
            'active': bool(tmpl.active),
            'sale_ok': bool(tmpl.sale_ok),
            'available_in_pos': bool(tmpl.available_in_pos),
            'type': tmpl.type,
            'is_storable': bool(getattr(tmpl, 'is_storable', False)),
            'list_price': float(tmpl.list_price),
            'default_code': tmpl.default_code or False,
            'barcode': tmpl.barcode or False,
            'description_sale': tmpl.description_sale or False,
            'uom_name': tmpl.uom_id.name if tmpl.uom_id else False,
            'uom_po_name': tmpl.uom_po_id.name if tmpl.uom_po_id else False,
            'taxes': [self._serialize_tax(t) for t in taxes],
            'pos_categories': pos_cats,
            'attribute_lines': attr_lines,
            'price_extras': price_extras,
            'variants': variants,
            'image_512': img or False,
        }

    @api.model
    def _build_changes_response(self, device, since_version=0, limit=100):
        config = self.env['pos.config'].sudo().browse(device['config']).exists()
        if not config or config.company_id.id != device['company']:
            raise UserError('Invalid device POS configuration')
        company = config.company_id
        shop_location = config.picking_type_id.default_location_src_id

        rows = self.sudo().search(
            [('id', '>', int(since_version))],
            order='id asc',
            limit=int(limit),
        )
        if not rows:
            return {
                'latest_version': int(since_version),
                'has_more': False,
                'changes': [],
            }

        latest_version = rows[-1].id
        has_more = bool(self.sudo().search_count([('id', '>', latest_version)]))

        # Deduplicate repeated edits to the same (model_name, record_uuid) keeping the latest row
        dedup = {}
        for row in rows:
            if row.company_id and row.company_id.id != company.id:
                continue
            dedup[(row.model_name, row.record_uuid)] = row

        ordered_rows = sorted(
            dedup.values(),
            key=lambda r: (MODEL_ORDER.get(r.model_name, 99), r.id),
        )

        changes = []
        for row in ordered_rows:
            if row.operation == 'delete':
                changes.append({
                    'version': row.id,
                    'model': row.model_name,
                    'operation': 'delete',
                    'sync_uuid': row.record_uuid,
                    'data': {},
                })
                continue

            if row.model_name == 'pos.category':
                rec = self.env['pos.category'].sudo().search(
                    [('sync_uuid', '=', row.record_uuid)], limit=1
                )
                if not rec and row.res_id:
                    rec = self.env['pos.category'].sudo().browse(row.res_id).exists()
                if not rec:
                    continue
                data = self._serialize_pos_category(rec)

            elif row.model_name == 'product.attribute':
                rec = self.env['product.attribute'].sudo().search(
                    [('sync_uuid', '=', row.record_uuid)], limit=1
                )
                if not rec and row.res_id:
                    rec = self.env['product.attribute'].sudo().browse(row.res_id).exists()
                if not rec:
                    continue
                data = self._serialize_attribute(rec)

            elif row.model_name == 'product.attribute.value':
                rec = self.env['product.attribute.value'].sudo().search(
                    [('sync_uuid', '=', row.record_uuid)], limit=1
                )
                if not rec and row.res_id:
                    rec = self.env['product.attribute.value'].sudo().browse(row.res_id).exists()
                if not rec:
                    continue
                data = self._serialize_attribute_value(rec)

            elif row.model_name == 'product.template':
                rec = self.env['product.template'].sudo().with_context(active_test=False).search(
                    [('sync_uuid', '=', row.record_uuid)], limit=1
                )
                if not rec and row.res_id:
                    rec = self.env['product.template'].sudo().with_context(active_test=False).browse(
                        row.res_id
                    ).exists()
                if not rec:
                    continue
                if rec.company_id and rec.company_id.id != company.id:
                    continue
                data = self._serialize_product_template(rec, company, shop_location)

            elif row.model_name == 'stock.quant':
                prod = self.env['product.product'].sudo().with_context(active_test=False).search(
                    [('sync_uuid', '=', row.record_uuid)], limit=1
                )
                if not prod and row.res_id:
                    prod = self.env['product.product'].sudo().with_context(active_test=False).browse(
                        row.res_id
                    ).exists()
                if not prod:
                    continue
                if prod.company_id and prod.company_id.id != company.id:
                    continue
                qty = (
                    prod.with_context(location=shop_location.id).qty_available
                    if shop_location
                    else prod.qty_available
                )
                data = {
                    'sync_uuid': _ensure_uuid(prod),
                    'template_sync_uuid': _ensure_uuid(prod.product_tmpl_id),
                    'default_code': prod.default_code or False,
                    'barcode': prod.barcode or False,
                    'name': prod.product_tmpl_id.name,
                    'signature': _variant_signature(prod.product_template_attribute_value_ids),
                    'qty_available': float(qty),
                }
            else:
                continue

            changes.append({
                'version': row.id,
                'model': row.model_name,
                'operation': 'upsert',
                'sync_uuid': row.record_uuid,
                'data': data,
            })

        return {
            'latest_version': latest_version,
            'has_more': has_more,
            'changes': changes,
        }

    # ------------------------------------------------------------------
    # TILL: Pull & Apply changes from Central
    # ------------------------------------------------------------------

    @api.model
    def _cron_pull_changes(self):
        if sync_role() == 'till':
            self._pull_once()

    @api.model
    def _pull_once(self, limit=100):
        if sync_role() != 'till':
            raise UserError('Till only')
        base = os.environ['POS_SYNC_URL'].rstrip('/')
        if not base.startswith('https://'):
            raise UserError('Use HTTPS')
        origin = os.environ['POS_SYNC_CONFIG']
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(%s, %s)', [0x4332544C, int(origin)])
        if not self.env.cr.fetchone()[0]:
            return 0

        with open('/run/secrets/pos_sync_key', encoding='utf8') as f:
            token = f.read().strip()
        headers = {'Authorization': 'Bearer ' + token}

        icp = self.env['ir.config_parameter'].sudo()
        applied_total = 0
        start = time.monotonic()

        # First retry any previously failed items whose backoff window has elapsed
        due_errors = self.env['central.sync.error'].sudo().search([
            ('state', '=', 'pending'),
            '|', ('next_retry_at', '=', False), ('next_retry_at', '<=', fields.Datetime.now()),
        ], order='id asc', limit=20)
        for err in due_errors:
            if err._attempt_apply():
                applied_total += 1

        for _ in range(5):
            if time.monotonic() - start > 30:
                break
            since = int(icp.get_param('central_to_till.last_version', '0') or '0')
            payload = None
            for attempt in range(2):
                try:
                    res = requests.get(
                        f'{base}/api/sync/v1/catalog/changes',
                        params={'since': since, 'limit': limit},
                        headers=headers,
                        timeout=(5, 25),
                        allow_redirects=False,
                    )
                    if res.status_code == 200:
                        payload = res.json()
                        break
                    _logger.warning('Central->Till pull HTTP %s (attempt %s): %s',
                                    res.status_code, attempt + 1, res.text[:200])
                    if res.status_code < 500:
                        break
                except (requests.RequestException, ValueError) as exc:
                    _logger.warning('Central->Till pull transport error (attempt %s): %s',
                                    attempt + 1, exc)
                if attempt == 0:
                    time.sleep(1)

            if payload is None:
                break

            changes = payload.get('changes', [])
            latest = int(payload.get('latest_version', since))

            ctx_env = self.sudo().with_context(central_to_till_applying=True)
            Err = self.env['central.sync.error'].sudo()
            for item in changes:
                try:
                    with self.env.cr.savepoint():
                        ctx_env._apply_change(item)
                    applied_total += 1
                    # Auto-resolve any prior error for this same record
                    stale = Err.search([
                        ('model_name', '=', item.get('model')),
                        ('record_uuid', '=', item.get('sync_uuid')),
                        ('state', 'in', ('pending', 'failed')),
                    ])
                    if stale:
                        stale.write({'state': 'resolved', 'next_retry_at': False, 'last_error': False})
                except Exception as exc:
                    _logger.error(
                        'Central->Till apply failed for %s %s (v%s); queued for retry: %s',
                        item.get('model'), item.get('sync_uuid'), item.get('version'), exc,
                    )
                    Err._record_failure(item, f'{type(exc).__name__}: {exc}')

            if latest > since:
                icp.set_param('central_to_till.last_version', str(latest))

            if not payload.get('has_more'):
                break

        return applied_total

    @api.model
    def _apply_change(self, item):
        model_name = item['model']
        op = item['operation']
        rec_uuid = item['sync_uuid']
        data = item.get('data') or {}

        if model_name == 'pos.category':
            self._apply_pos_category(op, rec_uuid, data)
        elif model_name == 'product.attribute':
            self._apply_attribute(op, rec_uuid, data)
        elif model_name == 'product.attribute.value':
            self._apply_attribute_value(op, rec_uuid, data)
        elif model_name == 'product.template':
            self._apply_product_template(op, rec_uuid, data)
        elif model_name == 'stock.quant':
            self._apply_stock_snapshot(rec_uuid, data)

    @api.model
    def _find_or_create_pos_category(self, rec_uuid, name, vals=None):
        Cat = self.env['pos.category'].sudo()
        cat = Cat.search([('sync_uuid', '=', rec_uuid)], limit=1)
        if not cat and name:
            cat = Cat.search([('name', '=', name), ('sync_linked', '=', False)], limit=1)
        write_vals = dict(vals or {})
        write_vals['sync_uuid'] = rec_uuid
        write_vals['sync_linked'] = True
        if name:
            write_vals.setdefault('name', name)
        if cat:
            cat.write(write_vals)
            return cat
        return Cat.create(write_vals)

    @api.model
    def _apply_pos_category(self, op, rec_uuid, data):
        Cat = self.env['pos.category'].sudo()
        if op == 'delete':
            cat = Cat.search([('sync_uuid', '=', rec_uuid)], limit=1)
            if cat:
                try:
                    cat.unlink()
                except Exception:
                    _logger.info('Could not unlink pos.category %s (in use), skipping', rec_uuid)
            return

        parent = False
        if data.get('parent_sync_uuid'):
            parent = self._find_or_create_pos_category(
                data['parent_sync_uuid'], data.get('parent_name') or 'Category'
            )
        vals = {
            'name': data['name'],
            'sequence': data.get('sequence', 0),
            'parent_id': parent.id if parent else False,
        }
        self._find_or_create_pos_category(rec_uuid, data['name'], vals)

    @api.model
    def _find_or_create_attribute(self, rec_uuid, name, create_variant='always',
                                  display_type='radio', sequence=0):
        Attr = self.env['product.attribute'].sudo()
        attr = Attr.search([('sync_uuid', '=', rec_uuid)], limit=1)
        if not attr and name:
            attr = Attr.search([('name', '=', name), ('sync_linked', '=', False)], limit=1)
        if attr:
            attr.write({
                'sync_uuid': rec_uuid,
                'sync_linked': True,
                'name': name,
                'display_type': display_type,
                'sequence': sequence,
            })
            return attr
        return Attr.create({
            'sync_uuid': rec_uuid,
            'sync_linked': True,
            'name': name,
            'create_variant': create_variant,
            'display_type': display_type,
            'sequence': sequence,
        })

    @api.model
    def _apply_attribute(self, op, rec_uuid, data):
        if op == 'delete':
            return
        self._find_or_create_attribute(
            rec_uuid,
            data['name'],
            create_variant=data.get('create_variant', 'always'),
            display_type=data.get('display_type', 'radio'),
            sequence=data.get('sequence', 0),
        )

    @api.model
    def _find_or_create_attribute_value(self, rec_uuid, name, attr, sequence=0):
        Val = self.env['product.attribute.value'].sudo()
        val = Val.search([('sync_uuid', '=', rec_uuid)], limit=1)
        if not val and name:
            val = Val.search([
                ('attribute_id', '=', attr.id),
                ('name', '=', name),
                ('sync_linked', '=', False),
            ], limit=1)
        if val:
            val.write({'sync_uuid': rec_uuid, 'sync_linked': True, 'name': name, 'sequence': sequence})
            return val
        return Val.create({
            'sync_uuid': rec_uuid,
            'sync_linked': True,
            'name': name,
            'attribute_id': attr.id,
            'sequence': sequence,
        })

    @api.model
    def _apply_attribute_value(self, op, rec_uuid, data):
        if op == 'delete':
            return
        attr = self._find_or_create_attribute(
            data['attribute_sync_uuid'], data['attribute_name']
        )
        self._find_or_create_attribute_value(
            rec_uuid, data['name'], attr, sequence=data.get('sequence', 0)
        )

    @api.model
    def _match_taxes(self, tax_specs, company):
        Tax = self.env['account.tax'].sudo()
        matched = []
        for spec in tax_specs or []:
            tax = Tax.search([
                ('company_id', '=', company.id),
                ('type_tax_use', '=', spec['type_tax_use']),
                ('name', '=', spec['name']),
                ('amount', '=', spec['amount']),
            ], limit=1)
            if not tax:
                tax = Tax.search([
                    ('company_id', '=', company.id),
                    ('type_tax_use', '=', spec['type_tax_use']),
                    ('amount', '=', spec['amount']),
                ], limit=1)
            if tax:
                matched.append(tax.id)
        return matched

    @api.model
    def _apply_product_template(self, op, rec_uuid, data):
        Tmpl = self.env['product.template'].sudo().with_context(active_test=False)
        tmpl = Tmpl.search([('sync_uuid', '=', rec_uuid)], limit=1)

        if op == 'delete':
            if tmpl:
                tmpl.write({'active': False, 'available_in_pos': False})
            return

        # Fallback match ONLY unlinked pre-sync templates (never hijack an already-linked renamed product!)
        if not tmpl and data.get('default_code'):
            tmpl = Tmpl.search([('default_code', '=', data['default_code']), ('sync_linked', '=', False)], limit=1)
        if not tmpl and data.get('barcode'):
            tmpl = Tmpl.search([('barcode', '=', data['barcode']), ('sync_linked', '=', False)], limit=1)
        if not tmpl and data.get('name'):
            tmpl = Tmpl.search([('name', '=', data['name']), ('sync_linked', '=', False)], limit=1)

        company = self.env.company
        if os.environ.get('POS_SYNC_CONFIG'):
            cfg = self.env['pos.config'].sudo().browse(int(os.environ['POS_SYNC_CONFIG'])).exists()
            if cfg:
                company = cfg.company_id

        # Match / create POS categories
        pos_cat_ids = [
            self._find_or_create_pos_category(c['sync_uuid'], c['name']).id
            for c in (data.get('pos_categories') or [])
        ]

        # Match taxes
        tax_ids = self._match_taxes(data.get('taxes'), company)

        # Match UoM
        uom = False
        uom_po = False
        if data.get('uom_name'):
            uom = self.env['uom.uom'].sudo().search([('name', '=', data['uom_name'])], limit=1)
        if data.get('uom_po_name'):
            uom_po = self.env['uom.uom'].sudo().search([('name', '=', data['uom_po_name'])], limit=1)

        vals = {
            'sync_uuid': rec_uuid,
            'sync_linked': True,
            'name': data['name'],
            'active': bool(data.get('active', True)),
            'sale_ok': bool(data.get('sale_ok', True)),
            'available_in_pos': bool(data.get('available_in_pos', True)),
            'type': data.get('type', 'consu'),
            'list_price': float(data.get('list_price', 0.0)),
            'description_sale': data.get('description_sale') or False,
            'pos_categ_ids': [Command.set(pos_cat_ids)],
            'taxes_id': [Command.set(tax_ids)],
        }
        if hasattr(Tmpl, 'is_storable'):
            vals['is_storable'] = bool(data.get('is_storable', False))
        if uom:
            vals['uom_id'] = uom.id
        if uom_po:
            vals['uom_po_id'] = uom_po.id
        if not data.get('attribute_lines'):
            vals['default_code'] = data.get('default_code') or False
            vals['barcode'] = data.get('barcode') or False
        if data.get('image_512'):
            vals['image_1920'] = data['image_512']

        if tmpl:
            tmpl.write(vals)
        else:
            tmpl = Tmpl.create(vals)

        # Sync attribute lines (variants) if present
        attr_lines_spec = data.get('attribute_lines') or []
        if attr_lines_spec:
            existing_by_attr = {line.attribute_id.id: line for line in tmpl.attribute_line_ids}
            seen_attr_ids = set()
            for spec in attr_lines_spec:
                attr = self._find_or_create_attribute(
                    spec['attr_sync_uuid'],
                    spec['attr_name'],
                    create_variant=spec.get('create_variant', 'always'),
                    display_type=spec.get('display_type', 'radio'),
                )
                seen_attr_ids.add(attr.id)
                val_ids = [
                    self._find_or_create_attribute_value(v['val_sync_uuid'], v['name'], attr).id
                    for v in spec.get('values', [])
                ]
                if attr.id in existing_by_attr:
                    existing_by_attr[attr.id].write({'value_ids': [Command.set(val_ids)]})
                else:
                    self.env['product.template.attribute.line'].sudo().create({
                        'product_tmpl_id': tmpl.id,
                        'attribute_id': attr.id,
                        'value_ids': [Command.set(val_ids)],
                    })

            # Apply price_extra on ptavs
            price_extras = data.get('price_extras') or {}
            for ptav in tmpl.attribute_line_ids.product_template_value_ids:
                key = f"{ptav.attribute_id.name}::{ptav.name}"
                desired = float(price_extras.get(key, 0.0))
                if ptav.price_extra != desired:
                    ptav.write({'price_extra': desired})

        # Sync variant-level fields (sync_uuid, default_code, barcode, active, central_qty_available)
        local_vars = tmpl.product_variant_ids.with_context(active_test=False)
        for vspec in (data.get('variants') or []):
            sig = vspec.get('signature') or []
            var = local_vars.filtered(lambda p: p.sync_uuid == vspec['sync_uuid'])[:1]
            if not var:
                var = local_vars.filtered(
                    lambda p: _variant_signature(p.product_template_attribute_value_ids) == sig
                )[:1]
            if var:
                var.write({
                    'sync_uuid': vspec['sync_uuid'],
                    'sync_linked': True,
                    'default_code': vspec.get('default_code') or False,
                    'barcode': vspec.get('barcode') or False,
                    'active': bool(vspec.get('active', True)),
                    'central_qty_available': float(vspec.get('qty_available', 0.0)),
                })
                var._sync_till_local_quant()

    @api.model
    def _apply_stock_snapshot(self, rec_uuid, data):
        Prod = self.env['product.product'].sudo().with_context(active_test=False)
        prod = Prod.search([('sync_uuid', '=', rec_uuid)], limit=1)
        if not prod and data.get('default_code'):
            prod = Prod.search([('default_code', '=', data['default_code']), ('sync_linked', '=', False)], limit=1)
        if not prod and data.get('barcode'):
            prod = Prod.search([('barcode', '=', data['barcode']), ('sync_linked', '=', False)], limit=1)
        if not prod and data.get('name'):
            sig = data.get('signature') or []
            candidates = Prod.search([('product_tmpl_id.name', '=', data['name']), ('sync_linked', '=', False)])
            prod = candidates.filtered(
                lambda p: _variant_signature(p.product_template_attribute_value_ids) == sig
            )[:1]
        if prod:
            prod.write({
                'sync_uuid': rec_uuid,
                'sync_linked': True,
                'central_qty_available': float(data.get('qty_available', 0.0)),
            })
            prod._sync_till_local_quant()
