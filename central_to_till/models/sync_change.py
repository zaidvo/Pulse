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
from odoo.addons.pos_sync.monitor import reason

_logger = logging.getLogger(__name__)

# Exponential retry backoff in minutes: 1m -> 2m -> 5m -> 15m -> 30m
RETRY_BACKOFF_MINUTES = (1, 2, 5, 15, 30)
MAX_RETRIES = len(RETRY_BACKOFF_MINUTES)
PULL_IN_PROGRESS = 'Catalog download still in progress.'

# Dependency order for applying changes on Till
MODEL_ORDER = {
    'account.tax': 5,
    'product.tag': 6,
    'pos.category': 10,
    'product.attribute': 20,
    'product.attribute.value': 30,
    'product.template': 40,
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


def _checked_uuid(value):
    if not isinstance(value, str) or not value or str(uuid.UUID(value)) != value:
        raise UserError('Missing or invalid catalog sync UUID')
    return value


def _value_uuids(variant):
    return sorted(_checked_uuid(v.product_attribute_value_id.sync_uuid)
                  for v in variant.product_template_attribute_value_ids)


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


class CatalogPosConfig(models.Model):
    _inherit = 'pos.config'

    till_catalog_revision = fields.Integer(compute='_compute_till_catalog_revision')

    def _till_channels(self, details):
        channels = super()._till_channels(details)
        history = self.env['pos.sync.activity'].sudo()
        domain = [('config_id', '=', self.id), ('channel', '=', 'Catalog')]
        check = history.search(domain, limit=1)
        last = history.search(domain + [('successful', '=', True)], limit=1)
        errors = self.env['central.sync.error'].sudo()
        unresolved = [('state', 'in', ('pending', 'failed'))]
        count = errors.search_count(unresolved)
        label, tone, hint = 'Current', 'success', 'The last catalog check completed.'
        if not check:
            label, tone, hint = 'Waiting', 'secondary', 'No catalog check recorded yet.'
        elif check.detail == PULL_IN_PROGRESS:
            label, tone, hint = 'Updating', 'warning', check.detail
        elif not check.successful:
            label, tone, hint = 'Check failed', 'danger', check.detail
        elif check.write_date < fields.Datetime.now() - timedelta(minutes=5):
            label, tone, hint = 'Delayed', 'warning', 'No recent catalog check. Ask a manager to check the pull job.'
        if count:
            failure = errors.search([('state', '=', 'failed')], limit=1)
            issue = failure or errors.search(unresolved, limit=1)
            label, tone = ('Failed', 'danger') if failure else ('Retrying', 'warning')
            if check and not check.successful and check.detail != PULL_IN_PROGRESS:
                tone = 'danger'
            hint = f'Change #{issue.version} · {reason(issue.last_error)} ' + (
                'Manager retry required.' if failure else 'Will retry automatically.')
            if check and not check.successful:
                hint += ' ' + check.detail
        logs = []
        if details:
            logs.extend((r.write_date, r.detail) for r in history.search(domain, limit=8))
            for row in self.env['till.sync.log'].sudo().search([], limit=20):
                # Summary also contains product costs. Only expose the item name.
                title = row.model_name
                try:
                    name = json.loads(row.payload_json or '{}').get('data', {}).get('name')
                    if isinstance(name, str) and name:
                        title = name[:80]
                except (ValueError, AttributeError):
                    pass
                outcome = 'Applied' if row.state == 'applied' else 'Failed. ' + reason(row.error_message)
                logs.append((row.create_date, f'Change #{row.version} · {title} · {outcome}'))
        channels['catalog'] = dict(label=label, tone=tone, hint=hint, count=count,
                                   last=last.write_date, logs=sorted(logs, reverse=True)[:20])
        return channels

    def _compute_till_catalog_revision(self):
        # Read in the same transaction as the POS catalog. A successful retry
        # can have an older Central version, so use the local applied log ID.
        target = os.getenv('POS_SYNC_CONFIG') if sync_role() == 'till' else None
        for config in self:
            config.till_catalog_revision = 0
            if str(config.id) == target:
                last = self.env['till.sync.log'].sudo().search(
                    [('state', '=', 'applied')], order='id desc', limit=1)
                config.till_catalog_revision = (last.id or 0) + 1

    @api.model
    def _notify_till_catalog(self):
        target = os.getenv('POS_SYNC_CONFIG')
        if sync_role() == 'till' and target:
            config = self.sudo().browse(int(target)).exists()
            if config:
                config.invalidate_recordset(['till_catalog_revision'])
                config._notify('TILL_CATALOG_UPDATED', {'revision': config.till_catalog_revision})


class TillSyncLog(models.Model):
    _name = 'till.sync.log'
    _description = 'Till Incoming Sync History (Changes Received from Central)'
    _order = 'id desc'

    version = fields.Integer(string='Central Version', index=True)
    model_name = fields.Char(string='Model', required=True, index=True)
    operation = fields.Char(default='upsert')
    record_uuid = fields.Char(string='Record UUID', index=True)
    summary = fields.Char(string='Details')
    state = fields.Selection(
        [('applied', 'Applied'), ('failed', 'Failed')],
        default='applied',
        required=True,
        index=True,
    )
    payload_json = fields.Text(string='Raw Payload')
    error_message = fields.Text(string='Error')

    @api.model
    def _build_summary(self, item):
        model = item.get('model') or ''
        op = item.get('operation') or 'upsert'
        data = item.get('data') or {}
        if model == 'product.template':
            return (
                f"{op}: {data.get('name', '?')} | price={data.get('list_price')} "
                f"| cost={data.get('standard_price')} | sku={data.get('default_code') or '-'}"
            )
        if model in ('pos.category', 'product.attribute', 'product.attribute.value', 'product.tag'):
            return f"{op}: {data.get('name', '?')}"
        return f"{op}: {model}"

    @api.model
    def _log_received(self, item, state='applied', error_message=False):
        return self.sudo().create({
            'version': int(item.get('version') or 0),
            'model_name': item.get('model') or 'unknown',
            'operation': item.get('operation') or 'upsert',
            'record_uuid': item.get('sync_uuid') or '',
            'summary': self._build_summary(item),
            'state': state,
            'payload_json': json.dumps(item),
            'error_message': str(error_message)[:2000] if error_message else False,
        })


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
            self.env['till.sync.log']._log_received(item, state='applied')
            self.sudo().write({'state': 'resolved', 'next_retry_at': False, 'last_error': False})
            return True
        except Exception as exc:
            _logger.warning('Central->Till retry failed for error #%s (%s %s): %s',
                            self.id, self.model_name, self.record_uuid, exc)
            self.env['till.sync.log']._log_received(item, state='failed', error_message=f'{type(exc).__name__}: {exc}')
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
        if resolved:
            self.env['pos.config']._notify_till_catalog()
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
    _description = 'Central to Till Catalog Change Log'
    _order = 'id desc'

    model_name = fields.Selection(
        [
            ('account.tax', 'Tax'),
            ('product.tag', 'Product Tag'),
            ('pos.category', 'POS Category'),
            ('product.attribute', 'Product Attribute'),
            ('product.attribute.value', 'Product Attribute Value'),
            ('product.template', 'Product Template'),
            ('stock.quant', 'Historical stock entry'),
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
                    company_id=False):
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
        })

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
    def _serialize_category_path(self, categ):
        """Serialize product.category hierarchy from root to leaf."""
        path = []
        cur = categ
        while cur:
            path.append(cur.name)
            cur = cur.parent_id
        path.reverse()
        return path

    @api.model
    def _serialize_tag(self, tag):
        tag = tag.with_context(lang='en_US')
        return dict(sync_uuid=_ensure_uuid(tag), name=tag.name, color=tag.color, sequence=tag.sequence)

    @api.model
    def _serialize_product_template(self, tmpl, company):
        tmpl = tmpl.with_company(company).with_context(active_test=False)
        taxes = tmpl.taxes_id.filtered(lambda t: t.company_id == company)
        supplier_taxes = tmpl.supplier_taxes_id.filtered(lambda t: t.company_id == company)
        pos_cats = []
        for c in tmpl.pos_categ_ids:
            pos_cats.append({
                'sync_uuid': _ensure_uuid(c),
                'name': c.name,
            })

        tags = [
            self._serialize_tag(t)
            for t in getattr(tmpl, 'product_tag_ids', self.env['product.tag'])
        ]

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

        # Prices belong to this template. Keep the label map for older tills.
        price_extras_by_uuid = {}
        price_extras = {}
        for ptav in tmpl.attribute_line_ids.product_template_value_ids:
            if ptav.price_extra:
                price_extras_by_uuid[_ensure_uuid(ptav.product_attribute_value_id)] = ptav.price_extra
                key = f"{ptav.attribute_id.name}::{ptav.name}"
                price_extras[key] = ptav.price_extra

        variants = []
        for var in tmpl.product_variant_ids.with_company(company).with_context(active_test=False):
            var_img = getattr(var, 'image_variant_512', False)
            if isinstance(var_img, bytes):
                var_img = var_img.decode('ascii')
            var_tags = [
                self._serialize_tag(t)
                for t in getattr(var, 'additional_product_tag_ids', self.env['product.tag'])
            ]
            packagings = [
                {
                    'sync_uuid': _ensure_uuid(pk),
                    'name': pk.name,
                    'qty': float(pk.qty),
                    'barcode': pk.barcode or False,
                    'sales': bool(getattr(pk, 'sales', True)),
                    'purchase': bool(getattr(pk, 'purchase', True)),
                    'sequence': pk.sequence,
                }
                for pk in getattr(var, 'packaging_ids', self.env['product.packaging'])
            ]
            variants.append({
                'sync_uuid': _ensure_uuid(var),
                'default_code': var.default_code or False,
                'barcode': var.barcode or False,
                'active': bool(var.active),
                'standard_price': float(var.standard_price),
                'weight': float(var.weight or 0.0),
                'volume': float(var.volume or 0.0),
                'additional_tags': var_tags,
                'packagings': packagings,
                'image_variant_512': var_img or False,
                'value_uuids': _value_uuids(var),
                'signature': _variant_signature(var.product_template_attribute_value_ids),
            })

        img = tmpl.image_512
        if isinstance(img, bytes):
            img = img.decode('ascii')

        inc_acc = getattr(tmpl, 'property_account_income_id', False)
        exp_acc = getattr(tmpl, 'property_account_expense_id', False)

        return {
            'sync_uuid': _ensure_uuid(tmpl),
            'name': tmpl.name,
            'active': bool(tmpl.active),
            'sale_ok': bool(tmpl.sale_ok),
            'purchase_ok': bool(tmpl.purchase_ok),
            'available_in_pos': bool(tmpl.available_in_pos),
            'to_weight': bool(getattr(tmpl, 'to_weight', False)),
            'is_favorite': bool(getattr(tmpl, 'is_favorite', False)),
            'type': tmpl.type,
            'is_storable': bool(getattr(tmpl, 'is_storable', False)),
            'tracking': getattr(tmpl, 'tracking', 'none') or 'none',
            'sequence': tmpl.sequence,
            'color': tmpl.color,
            'list_price': float(tmpl.list_price),
            'standard_price': float(tmpl.standard_price),
            'default_code': tmpl.default_code or False,
            'barcode': tmpl.barcode or False,
            'weight': float(tmpl.weight or 0.0),
            'volume': float(tmpl.volume or 0.0),
            'sale_delay': int(getattr(tmpl, 'sale_delay', 0) or 0),
            'invoice_policy': getattr(tmpl, 'invoice_policy', False) or False,
            'purchase_method': getattr(tmpl, 'purchase_method', False) or False,
            'expense_policy': getattr(tmpl, 'expense_policy', False) or False,
            'description': tmpl.description or False,
            'description_sale': tmpl.description_sale or False,
            'description_purchase': tmpl.description_purchase or False,
            'public_description': getattr(tmpl, 'public_description', False) or False,
            'description_picking': getattr(tmpl, 'description_picking', False) or False,
            'description_pickingin': getattr(tmpl, 'description_pickingin', False) or False,
            'description_pickingout': getattr(tmpl, 'description_pickingout', False) or False,
            'sale_line_warn': getattr(tmpl, 'sale_line_warn', False) or False,
            'sale_line_warn_msg': getattr(tmpl, 'sale_line_warn_msg', False) or False,
            'purchase_line_warn': getattr(tmpl, 'purchase_line_warn', False) or False,
            'purchase_line_warn_msg': getattr(tmpl, 'purchase_line_warn_msg', False) or False,
            'categ_path': self._serialize_category_path(tmpl.categ_id) if tmpl.categ_id else [],
            'uom_name': tmpl.uom_id.name if tmpl.uom_id else False,
            'uom_po_name': tmpl.uom_po_id.name if tmpl.uom_po_id else False,
            'taxes': [self._serialize_tax(t) for t in taxes],
            'supplier_taxes': [self._serialize_tax(t) for t in supplier_taxes],
            'pos_categories': pos_cats,
            'product_tags': tags,
            'account_income_code': inc_acc.code if inc_acc else False,
            'account_expense_code': exp_acc.code if exp_acc else False,
            'attribute_lines': attr_lines,
            'price_extras': price_extras,
            'price_extras_by_uuid': price_extras_by_uuid,
            'variants': variants,
            'image_512': img or False,
        }

    @api.model
    def _build_changes_response(self, device, since_version=0, limit=100):
        config = self.env['pos.config'].sudo().browse(device['config']).exists()
        if not config or config.company_id.id != device['company']:
            raise UserError('Invalid device POS configuration')
        company = config.company_id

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
            if row.model_name not in MODEL_ORDER:  # Skip old stock rows, advancing the cursor.
                continue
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

            if row.model_name == 'product.tag':
                tag = self.env['product.tag'].sudo().search([('sync_uuid', '=', row.record_uuid)])
                if not tag:
                    continue
                data = self._serialize_tag(tag)
            elif row.model_name == 'account.tax':
                rec = self.env['account.tax'].sudo().with_context(active_test=False).search([
                    ('sync_uuid', '=', row.record_uuid), ('company_id', '=', company.id),
                ], limit=1)
                if not rec:
                    continue
                data = self._serialize_tax(rec)
            elif row.model_name == 'pos.category':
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
                data = self._serialize_product_template(rec, company)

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
        checkpoint = 'central_to_till.last_version'
        saved = icp.get_param(checkpoint)
        if saved is False:
            # A restored Central backup contains the catalog and its change log.
            # Only the local snapshot is safe here: Central may have moved ahead.
            since = self.sudo().search([], order='id desc', limit=1).id or 0
            icp.set_param(checkpoint, str(since))
            _logger.info('Initialized till catalog checkpoint from local snapshot at %s', since)
        else:
            since = int(saved)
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

        poll_message = PULL_IN_PROGRESS
        complete = False
        for _ in range(5):
            if time.monotonic() - start > 30:
                break
            payload = None
            for attempt in range(2):
                try:
                    res = requests.get(
                        f'{base}/api/sync/v1/catalog/changes',
                        params={'since': since, 'limit': limit, 'catalog_only': '1', 'tax_uuid': '1'},
                        headers=headers,
                        timeout=(5, 25),
                        allow_redirects=False,
                    )
                    if res.status_code == 200:
                        payload = res.json()
                        break
                    poll_message = reason('Sync HTTP %s' % res.status_code)
                    _logger.warning('Central->Till pull HTTP %s (attempt %s): %s',
                                    res.status_code, attempt + 1, res.text[:200])
                    if res.status_code < 500:
                        break
                except (requests.RequestException, ValueError) as exc:
                    poll_message = reason('Transport or response error')
                    _logger.warning('Central->Till pull transport error (attempt %s): %s',
                                    attempt + 1, exc)
                if attempt == 0:
                    time.sleep(1)

            if not isinstance(payload, dict) or not isinstance(payload.get('changes'), list):
                if payload is not None or poll_message == PULL_IN_PROGRESS:
                    poll_message = reason('Transport or response error')
                break

            changes = payload.get('changes', [])
            latest = int(payload.get('latest_version', since))

            ctx_env = self.sudo().with_context(central_to_till_applying=True)
            Err = self.env['central.sync.error'].sudo()
            TillLog = self.env['till.sync.log'].sudo()
            for item in changes:
                if item.get('model') == 'stock.quant':  # Pre-upgrade central
                    continue
                try:
                    with self.env.cr.savepoint():
                        ctx_env._apply_change(item)
                    TillLog._log_received(item, state='applied')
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
                    TillLog._log_received(item, state='failed', error_message=f'{type(exc).__name__}: {exc}')
                    Err._record_failure(item, f'{type(exc).__name__}: {exc}')

            if latest > since:
                since = latest
                icp.set_param(checkpoint, str(since))

            if not payload.get('has_more'):
                complete = True
                poll_message = 'Catalog checked with central.'
                break

        self.env['pos.sync.activity']._record('Catalog', poll_message, complete)
        if applied_total:
            self.env['pos.config']._notify_till_catalog()
        return applied_total

    @api.model
    def _apply_change(self, item):
        model_name = item['model']
        op = item['operation']
        rec_uuid = _checked_uuid(item['sync_uuid'])
        data = item.get('data') or {}
        if data.get('sync_uuid', rec_uuid) != rec_uuid:
            raise UserError('Catalog change and record UUIDs differ')

        if model_name == 'product.tag':
            if op == 'delete':
                self.env['product.tag'].sudo().search([('sync_uuid', '=', rec_uuid)]).unlink()
            else:
                self._sync_tag(dict(data, sync_uuid=rec_uuid), direct=True)
        elif model_name == 'account.tax':
            self._apply_tax(op, rec_uuid, data, self._catalog_company())
        elif model_name == 'pos.category':
            self._apply_pos_category(op, rec_uuid, data)
        elif model_name == 'product.attribute':
            self._apply_attribute(op, rec_uuid, data)
        elif model_name == 'product.attribute.value':
            self._apply_attribute_value(op, rec_uuid, data)
        elif model_name == 'product.template':
            self._apply_product_template(op, rec_uuid, data)

    @api.model
    def _find_or_create_pos_category(self, rec_uuid, name, vals=None):
        _checked_uuid(rec_uuid)
        Cat = self.env['pos.category'].sudo()
        cat = Cat.search([('sync_uuid', '=', rec_uuid)], limit=1)
        write_vals = dict(vals or {})
        if name:
            write_vals.setdefault('name', name)
        if cat:
            cat.write(write_vals)
            return cat
        return Cat.create(dict(write_vals, sync_uuid=rec_uuid))

    @api.model
    def _apply_pos_category(self, op, rec_uuid, data):
        _checked_uuid(rec_uuid)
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
                                  display_type=None, sequence=None):
        _checked_uuid(rec_uuid)
        Attr = self.env['product.attribute'].sudo().with_context(active_test=False)
        attr = Attr.search([('sync_uuid', '=', rec_uuid)], limit=1)
        # A value or template may only reference its parent attribute.
        vals = {'name': name}
        if display_type is not None:
            vals['display_type'] = display_type
        if sequence is not None:
            vals['sequence'] = sequence
        if attr:
            attr.write(vals)
            return attr
        return Attr.create(dict(vals, sync_uuid=rec_uuid, create_variant=create_variant))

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
    def _find_or_create_attribute_value(self, rec_uuid, name, attr, sequence=None):
        _checked_uuid(rec_uuid)
        Val = self.env['product.attribute.value'].sudo().with_context(active_test=False)
        val = Val.search([('sync_uuid', '=', rec_uuid)], limit=1)
        vals = {'name': name}
        if sequence is not None:
            vals['sequence'] = sequence
        if val:
            if val.attribute_id != attr:
                raise UserError('Attribute value UUID belongs to another attribute')
            val.write(vals)
            return val
        return Val.create(dict(vals, sync_uuid=rec_uuid, attribute_id=attr.id))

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
    def _catalog_company(self):
        if os.environ.get('POS_SYNC_CONFIG'):
            cfg = self.env['pos.config'].sudo().browse(int(os.environ['POS_SYNC_CONFIG'])).exists()
            if not cfg:
                raise UserError('Invalid till configuration')
            return cfg.company_id
        return self.env.company

    @api.model
    def _find_or_create_category_path(self, path):
        """Find or create a product.category hierarchy from root to leaf."""
        if not path:
            return False
        Cat = self.env['product.category'].sudo()
        parent = False
        for seg in path:
            domain = [('name', '=', seg), ('parent_id', '=', parent.id if parent else False)]
            cat = Cat.search(domain, limit=1)
            if not cat:
                cat = Cat.create({'name': seg, 'parent_id': parent.id if parent else False})
            parent = cat
        return parent

    @api.model
    def _sync_tag(self, spec, direct=False):
        Tag = self.env['product.tag'].sudo().with_context(lang='en_US')
        if 'sync_uuid' not in spec:
            # A queued legacy product cannot safely rename or recreate a tag.
            tag = Tag.search([('name', '=', spec['name'])])
            if len(tag) != 1:
                raise UserError('Unmatched legacy tag: %s' % spec['name'])
            return tag
        key = _checked_uuid(spec['sync_uuid'])
        tag = Tag.search([('sync_uuid', '=', key)])
        vals = {k: spec[k] for k in ('name', 'color', 'sequence')}
        if tag:
            # A retried product snapshot must not undo a later tag edit.
            if direct:
                tag.write(vals)
            return tag
        if self.env['till.sync.log'].sudo().search_count([
                ('model_name', '=', 'product.tag'), ('record_uuid', '=', key),
                ('operation', '=', 'delete'), ('state', '=', 'applied')], limit=1):
            return Tag
        return Tag.create(dict(vals, sync_uuid=key))

    @api.model
    def _find_or_create_product_tags(self, tag_specs):
        return [tag.id for tag in map(self._sync_tag, tag_specs or []) if tag]

    @api.model
    def _unlinked_product(self, data, company):
        Product = self.env['product.product'].sudo().with_context(active_test=False)
        variants = data.get('variants') or []
        specs = [data, *variants]
        domain = [('company_id', 'in', [False, company.id])]
        codes = {s['default_code'] for s in specs if s.get('default_code')}
        bars = {s['barcode'] for s in specs if s.get('barcode')}
        if not codes and not bars:
            return Product
        matches = Product.search(domain + ['|', ('default_code', 'in', list(codes)),
                                            ('barcode', 'in', list(bars))], limit=2)
        if not matches:
            return Product
        if len(matches) != 1 or matches.product_tmpl_id.sync_linked:
            raise UserError('SKU or barcode is ambiguous or already linked to another product.')
        tmpl = matches.product_tmpl_id
        if (len(variants) != 1 or data.get('attribute_lines') or tmpl.attribute_line_ids
                or len(tmpl.product_variant_ids) != 1 or variants[0].get('value_uuids')
                or variants[0].get('signature')):
            raise UserError('Cannot safely link product variants by SKU or barcode.')
        if (len(codes) > 1 or len(bars) > 1
                or (codes and matches.default_code and matches.default_code not in codes)
                or (bars and matches.barcode and matches.barcode not in bars)):
            raise UserError('SKU and barcode conflict with the local product.')
        return matches

    @api.model
    def _apply_product_template(self, op, rec_uuid, data):
        _checked_uuid(rec_uuid)
        Tmpl = self.env['product.template'].sudo().with_context(active_test=False)
        tmpl = Tmpl.search([('sync_uuid', '=', rec_uuid)], limit=1)

        if op == 'delete':
            if tmpl:
                tmpl.write({'active': False, 'available_in_pos': False, 'sync_linked': True})
            return

        company = self._catalog_company()
        Tmpl = Tmpl.with_company(company)
        if not tmpl:
            candidate = self._unlinked_product(data, company)
            if candidate:
                tmpl = candidate.product_tmpl_id
                candidate.write({'sync_uuid': _checked_uuid(data['variants'][0]['sync_uuid'])})

        # Match / create POS categories
        pos_cat_ids = [
            self._find_or_create_pos_category(c['sync_uuid'], c['name']).id
            for c in (data.get('pos_categories') or [])
        ]

        # Match / create internal product category
        categ = self._find_or_create_category_path(data.get('categ_path') or [])

        # Match sales & supplier taxes
        tax_ids = self._match_taxes(data.get('taxes'), company, 'sale')
        supplier_tax_ids = self._match_taxes(data.get('supplier_taxes'), company, 'purchase')

        # Match / create product tags
        tag_ids = self._find_or_create_product_tags(data.get('product_tags'))

        # Match UoM
        uom = False
        uom_po = False
        if data.get('uom_name'):
            uom = self.env['uom.uom'].sudo().search([('name', '=', data['uom_name'])], limit=1)
        if data.get('uom_po_name'):
            uom_po = self.env['uom.uom'].sudo().search([('name', '=', data['uom_po_name'])], limit=1)

        vals = {
            'name': data['name'],
            'active': bool(data.get('active', True)),
            'sale_ok': bool(data.get('sale_ok', True)),
            'purchase_ok': bool(data.get('purchase_ok', True)),
            'available_in_pos': bool(data.get('available_in_pos', True)),
            'type': data.get('type', 'consu'),
            'list_price': float(data.get('list_price', 0.0)),
            'description': data.get('description') or False,
            'description_sale': data.get('description_sale') or False,
            'description_purchase': data.get('description_purchase') or False,
            'pos_categ_ids': [Command.set(pos_cat_ids)],
            'taxes_id': [Command.set(tax_ids)],
            'supplier_taxes_id': [Command.set(supplier_tax_ids)],
        }
        if 'standard_price' in data and not data.get('attribute_lines'):
            vals['standard_price'] = float(data['standard_price'])
        if 'sequence' in data:
            vals['sequence'] = int(data['sequence'])
        if 'color' in data:
            vals['color'] = int(data['color'])
        if 'weight' in data and not data.get('attribute_lines'):
            vals['weight'] = float(data['weight'] or 0.0)
        if 'volume' in data and not data.get('attribute_lines'):
            vals['volume'] = float(data['volume'] or 0.0)
        if categ:
            vals['categ_id'] = categ.id
        if hasattr(Tmpl, 'is_storable'):
            vals['is_storable'] = bool(data.get('is_storable', False))
        if hasattr(Tmpl, 'to_weight') and 'to_weight' in data:
            vals['to_weight'] = bool(data['to_weight'])
        if hasattr(Tmpl, 'is_favorite') and 'is_favorite' in data:
            vals['is_favorite'] = bool(data['is_favorite'])
        if hasattr(Tmpl, 'tracking') and data.get('tracking'):
            vals['tracking'] = data['tracking']
        if hasattr(Tmpl, 'sale_delay') and 'sale_delay' in data:
            vals['sale_delay'] = int(data['sale_delay'] or 0)
        if hasattr(Tmpl, 'product_tag_ids') and 'product_tags' in data:
            vals['product_tag_ids'] = [Command.set(tag_ids)]

        for opt_field in (
            'invoice_policy', 'purchase_method', 'expense_policy',
            'public_description', 'description_picking', 'description_pickingin',
            'description_pickingout', 'sale_line_warn', 'sale_line_warn_msg',
            'purchase_line_warn', 'purchase_line_warn_msg',
        ):
            if opt_field in data and hasattr(Tmpl, opt_field):
                val = data[opt_field]
                if val is not False or opt_field.startswith(('public_', 'description_', 'sale_line_warn_msg', 'purchase_line_warn_msg')):
                    vals[opt_field] = val

        # Optional accounting accounts matched by code within company
        Acc = self.env['account.account'].sudo()
        if data.get('account_income_code') and hasattr(Tmpl, 'property_account_income_id'):
            acc = Acc.search([('code', '=', data['account_income_code'])], limit=1)
            if acc:
                vals['property_account_income_id'] = acc.id
        if data.get('account_expense_code') and hasattr(Tmpl, 'property_account_expense_id'):
            acc = Acc.search([('code', '=', data['account_expense_code'])], limit=1)
            if acc:
                vals['property_account_expense_id'] = acc.id

        if uom:
            vals['uom_id'] = uom.id
        if uom_po:
            vals['uom_po_id'] = uom_po.id
        if not data.get('attribute_lines'):
            vals['default_code'] = data.get('default_code') or False
            vals['barcode'] = data.get('barcode') or False
        if data.get('image_512'):
            vals['image_1920'] = data['image_512']

        existing_ids = set(tmpl.with_context(active_test=False).product_variant_ids.ids)
        vals.update(sync_uuid=rec_uuid, sync_linked=True)
        if tmpl:
            tmpl.with_company(company).write(vals)
        else:
            tmpl = Tmpl.create(vals)

        # Sync attribute lines (variants) if present
        attr_lines_spec = data.get('attribute_lines') or []
        if attr_lines_spec:
            existing_by_attr = {line.attribute_id.id: line for line in tmpl.attribute_line_ids}
            for spec in attr_lines_spec:
                attr = self._find_or_create_attribute(
                    spec['attr_sync_uuid'],
                    spec['attr_name'],
                    create_variant=spec.get('create_variant', 'always'),
                    display_type=spec.get('display_type', 'radio'),
                )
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

            # An empty UUID map explicitly clears all surcharges.
            by_uuid = 'price_extras_by_uuid' in data
            price_extras = data['price_extras_by_uuid'] if by_uuid else data.get('price_extras') or {}
            seen = set()
            for ptav in tmpl.attribute_line_ids.product_template_value_ids:
                if by_uuid:
                    key = _checked_uuid(ptav.product_attribute_value_id.sync_uuid)
                else:
                    key = f"{ptav.attribute_id.name}::{ptav.name}"
                    if key in price_extras and key in seen:
                        raise UserError('Ambiguous legacy variant price for %s. Refresh from upgraded Central.' % key)
                seen.add(key)
                desired = float(price_extras.get(key, 0.0))
                if ptav.price_extra != desired:
                    ptav.write({'price_extra': desired})
            if by_uuid and set(price_extras) - seen:
                raise UserError('Variant price refers to an unknown attribute value UUID.')

        # Sync variant-level fields (sync_uuid, SKU, barcode, cost price, weight, volume, tags, packagings, image)
        local_vars = tmpl.with_context(active_test=False).product_variant_ids.with_company(company)
        # Odoo generates provisional variants when we create a template or add options.
        # Never reassign a variant that existed before this import.
        generated = local_vars.filtered(lambda v: v.id not in existing_ids)
        Pack = self.env['product.packaging'].sudo()
        for vspec in (data.get('variants') or []):
            variant_uuid = _checked_uuid(vspec['sync_uuid'])
            var = local_vars.filtered(lambda v: v.sync_uuid == variant_uuid)
            if not var:
                if 'value_uuids' in vspec:
                    keys = sorted(_checked_uuid(key) for key in vspec['value_uuids'])
                    var = generated.filtered(lambda v: _value_uuids(v) == keys)
                else:
                    # Older queued snapshots lack value UUIDs. Only bind brand new rows.
                    sig = vspec.get('signature') or []
                    var = generated.filtered(lambda v: _variant_signature(v.product_template_attribute_value_ids) == sig)
                if len(var) != 1:
                    raise UserError('Cannot safely identify new variant %s' % variant_uuid)
                var.write({'sync_uuid': variant_uuid})
            generated -= var
            if var:
                vvals = {
                    'default_code': vspec.get('default_code') or False,
                    'barcode': vspec.get('barcode') or False,
                    'active': bool(vspec.get('active', True)),
                }
                if 'standard_price' in vspec:
                    vvals['standard_price'] = float(vspec['standard_price'])
                if 'weight' in vspec:
                    vvals['weight'] = float(vspec['weight'] or 0.0)
                if 'volume' in vspec:
                    vvals['volume'] = float(vspec['volume'] or 0.0)
                if 'additional_tags' in vspec and hasattr(var, 'additional_product_tag_ids'):
                    vvals['additional_product_tag_ids'] = [
                        Command.set(self._find_or_create_product_tags(vspec['additional_tags']))
                    ]
                if vspec.get('image_variant_512'):
                    vvals['image_variant_1920'] = vspec['image_variant_512']

                var.with_company(company).write(vvals)

                # Sync product packagings (box/pack barcodes)
                if 'packagings' in vspec:
                    existing_packs = var.packaging_ids
                    keep_ids = set()
                    legacy = False
                    for pspec in vspec['packagings']:
                        if 'sync_uuid' in pspec:
                            key = _checked_uuid(pspec['sync_uuid'])
                            pack = existing_packs.filtered(lambda p: p.sync_uuid == key)
                        else:
                            # Queued legacy snapshots must never replace an existing pack.
                            legacy = True
                            barcode = pspec.get('barcode') or False
                            pack = existing_packs.filtered(
                                lambda p: p.barcode == barcode and (barcode or p.name == pspec['name']))
                            if len(pack) != 1:
                                raise UserError('Cannot safely match legacy packaging. Refresh from Central.')
                        pvals = {
                            'name': pspec['name'],
                            'product_id': var.id,
                            'qty': float(pspec.get('qty', 1.0)),
                            'barcode': pspec.get('barcode') or False,
                            'sequence': int(pspec.get('sequence', 1)),
                        }
                        if hasattr(Pack, 'sales'):
                            pvals['sales'] = bool(pspec.get('sales', True))
                        if hasattr(Pack, 'purchase'):
                            pvals['purchase'] = bool(pspec.get('purchase', True))
                        if pack:
                            if pack.id in keep_ids:
                                raise UserError('Duplicate packaging in catalog update.')
                            pack.write(pvals)
                        else:
                            pack = Pack.create(dict(pvals, sync_uuid=key))
                        keep_ids.add(pack.id)
                    to_remove = existing_packs.filtered(lambda pk: pk.id not in keep_ids)
                    if to_remove:
                        if legacy or self.env['stock.move'].sudo().search_count(
                                [('product_packaging_id', 'in', to_remove.ids)], limit=1):
                            raise UserError('Cannot remove unmatched or referenced packaging. Check Central.')
                        to_remove.unlink()
