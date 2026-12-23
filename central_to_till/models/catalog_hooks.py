"""sync_uuid fields, Central change-log hooks, and Till edit guards."""
import uuid

from odoo import api, fields, models
from odoo.exceptions import UserError

from .sync_change import _ensure_uuid, sync_role

GUARDED_TEMPLATE_FIELDS = {
    'name',
    'list_price',
    'standard_price',
    'default_code',
    'barcode',
    'categ_id',
    'taxes_id',
    'supplier_taxes_id',
    'pos_categ_ids',
    'product_tag_ids',
    'available_in_pos',
    'sale_ok',
    'purchase_ok',
    'to_weight',
    'active',
    'type',
    'is_storable',
    'tracking',
    'weight',
    'volume',
    'sale_delay',
    'invoice_policy',
    'purchase_method',
    'expense_policy',
    'description',
    'description_sale',
    'description_purchase',
    'public_description',
    'uom_id',
    'uom_po_id',
    'attribute_line_ids',
}

GUARDED_PRODUCT_FIELDS = {
    'default_code',
    'barcode',
    'active',
    'lst_price',
    'standard_price',
    'weight',
    'volume',
    'additional_product_tag_ids',
}

GUARDED_CATEGORY_FIELDS = {
    'name',
    'parent_id',
    'sequence',
}


def _guard_till_edit(env, vals, guarded_fields, label):
    if sync_role() != 'till':
        return
    if (env.context.get('central_to_till_applying')
            or env.context.get('install_mode')
            or env.context.get('module')):
        return
    if guarded_fields.intersection(vals.keys()):
        raise UserError(
            f'{label} is managed on Central and cannot be edited locally on the Till.'
        )


def initialize_tags(cr):
    # Older tills created tags by name and may have different numeric IDs.
    cr.execute("SELECT id, name->>'en_US' FROM product_tag WHERE sync_uuid IS NULL")
    for ident, name in cr.fetchall():
        key = uuid.uuid5(uuid.NAMESPACE_URL, f'central_to_till/product.tag/{name}')
        cr.execute('UPDATE product_tag SET sync_uuid = %s WHERE id = %s', (str(key), ident))


class ProductTagSync(models.Model):
    _inherit = 'product.tag'

    sync_uuid = fields.Char(copy=False, readonly=True, index=True)
    _sql_constraints = [
        ('central_tag_uuid_unique', 'unique(sync_uuid)', 'Tag UUID must be unique.'),
    ]

    def _log_tags(self, operation='upsert'):
        for tag in self:
            self.env['central.sync.change']._log_change(
                'product.tag', _ensure_uuid(tag), operation=operation, res_id=tag.id)

    def _tag_templates(self):
        return self.product_template_ids | self.product_product_ids.product_tmpl_id

    def _log_tag_templates(self, templates):
        for tmpl in templates:
            self.env['central.sync.change']._log_change(
                'product.template', _ensure_uuid(tmpl), res_id=tmpl.id, company_id=tmpl.company_id.id)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        tags = super().create(vals_list)
        tags._log_tags()
        tags._log_tag_templates(tags._tag_templates())
        return tags

    def write(self, vals):
        links = {'product_template_ids', 'product_product_ids'} & vals.keys()
        before = self._tag_templates() if links else None
        result = super().write(vals)
        if {'name', 'color', 'sequence'} & vals.keys():
            self._log_tags()
        if links:
            self._log_tag_templates(before | self._tag_templates())
        return result

    def unlink(self):
        self._log_tags('delete')
        return super().unlink()


class PosCategorySync(models.Model):
    _inherit = 'pos.category'

    sync_uuid = fields.Char(
        string='Sync UUID',
        index=True,
        copy=False,
    )
    _sql_constraints = [
        ('central_pos_categ_sync_uuid_uniq', 'unique(sync_uuid)', 'Sync UUID must be unique.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        records = super().create(vals_list)
        Change = self.env['central.sync.change']
        for rec in records:
            Change._log_change('pos.category', _ensure_uuid(rec), res_id=rec.id)
        return records

    def write(self, vals):
        _guard_till_edit(self.env, vals, GUARDED_CATEGORY_FIELDS, 'POS Category')
        res = super().write(vals)
        Change = self.env['central.sync.change']
        for rec in self:
            Change._log_change('pos.category', _ensure_uuid(rec), res_id=rec.id)
        return res

    def unlink(self):
        if sync_role() == 'till' and not self.env.context.get('central_to_till_applying'):
            raise UserError('POS Category is managed on Central and cannot be deleted on the Till.')
        uuids = [(rec.sync_uuid, rec.id) for rec in self if rec.sync_uuid]
        res = super().unlink()
        Change = self.env['central.sync.change']
        for uid, rid in uuids:
            Change._log_change('pos.category', uid, res_id=rid, operation='delete')
        return res


class ProductAttributeSync(models.Model):
    _inherit = 'product.attribute'

    sync_uuid = fields.Char(
        string='Sync UUID',
        index=True,
        copy=False,
    )
    _sql_constraints = [
        ('central_prod_attr_sync_uuid_uniq', 'unique(sync_uuid)', 'Sync UUID must be unique.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        records = super().create(vals_list)
        Change = self.env['central.sync.change']
        for rec in records:
            Change._log_change('product.attribute', _ensure_uuid(rec), res_id=rec.id)
        return records

    def write(self, vals):
        res = super().write(vals)
        Change = self.env['central.sync.change']
        for rec in self:
            Change._log_change('product.attribute', _ensure_uuid(rec), res_id=rec.id)
        return res


class ProductAttributeValueSync(models.Model):
    _inherit = 'product.attribute.value'

    sync_uuid = fields.Char(
        string='Sync UUID',
        index=True,
        copy=False,
    )
    _sql_constraints = [
        ('central_prod_attr_val_sync_uuid_uniq', 'unique(sync_uuid)', 'Sync UUID must be unique.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        records = super().create(vals_list)
        Change = self.env['central.sync.change']
        for rec in records:
            Change._log_change('product.attribute.value', _ensure_uuid(rec), res_id=rec.id)
        return records

    def write(self, vals):
        res = super().write(vals)
        Change = self.env['central.sync.change']
        for rec in self:
            Change._log_change('product.attribute.value', _ensure_uuid(rec), res_id=rec.id)
        return res


class ProductTemplateSync(models.Model):
    _inherit = 'product.template'

    sync_linked = fields.Boolean(
        default=lambda self: sync_role() != 'till', copy=False, readonly=True,
        help='Protect this template and its variants from SKU or barcode reassignment.',
    )
    sync_uuid = fields.Char(
        string='Sync UUID',
        index=True,
        copy=False,
    )
    _sql_constraints = [
        ('central_prod_tmpl_sync_uuid_uniq', 'unique(sync_uuid)', 'Sync UUID must be unique.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        records = super().create(vals_list)
        Change = self.env['central.sync.change']
        for rec in records:
            Change._log_change(
                'product.template',
                _ensure_uuid(rec),
                res_id=rec.id,
                company_id=rec.company_id.id if rec.company_id else False,
            )
        return records

    def write(self, vals):
        _guard_till_edit(self.env, vals, GUARDED_TEMPLATE_FIELDS, 'Product')
        res = super().write(vals)
        Change = self.env['central.sync.change']
        for rec in self:
            Change._log_change(
                'product.template',
                _ensure_uuid(rec),
                res_id=rec.id,
                company_id=rec.company_id.id if rec.company_id else False,
            )
        return res

    def unlink(self):
        if sync_role() == 'till' and not self.env.context.get('central_to_till_applying'):
            raise UserError('Product is managed on Central and cannot be deleted on the Till.')
        items = [
            (rec.sync_uuid, rec.id, rec.company_id.id if rec.company_id else False)
            for rec in self
            if rec.sync_uuid
        ]
        res = super().unlink()
        Change = self.env['central.sync.change']
        for uid, rid, cid in items:
            Change._log_change('product.template', uid, res_id=rid, operation='delete', company_id=cid)
        return res


class ProductProductSync(models.Model):
    _inherit = 'product.product'

    sync_uuid = fields.Char(
        string='Sync UUID',
        index=True,
        copy=False,
    )
    _sql_constraints = [
        ('central_prod_var_sync_uuid_uniq', 'unique(sync_uuid)', 'Sync UUID must be unique.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        records = super().create(vals_list)
        Change = self.env['central.sync.change']
        for rec in records:
            _ensure_uuid(rec)
            if rec.product_tmpl_id:
                Change._log_change(
                    'product.template',
                    _ensure_uuid(rec.product_tmpl_id),
                    res_id=rec.product_tmpl_id.id,
                    company_id=rec.company_id.id if rec.company_id else False,
                )
        return records

    def write(self, vals):
        _guard_till_edit(self.env, vals, GUARDED_PRODUCT_FIELDS, 'Product Variant')
        res = super().write(vals)
        if set(vals.keys()) - {'sync_uuid'}:
            Change = self.env['central.sync.change']
            for tmpl in self.mapped('product_tmpl_id'):
                Change._log_change(
                    'product.template',
                    _ensure_uuid(tmpl),
                    res_id=tmpl.id,
                    company_id=tmpl.company_id.id if tmpl.company_id else False,
                )
        return res


def initialize_packaging(cr):
    # Older tills may have different numeric IDs. Bootstrap from the old
    # per-variant key once, then keep the stored UUID through all edits.
    cr.execute("""
        SELECT p.id, v.sync_uuid, p.barcode, p.name,
               count(*) OVER (PARTITION BY p.product_id, p.barcode, p.name)
          FROM product_packaging p JOIN product_product v ON v.id = p.product_id
         WHERE p.sync_uuid IS NULL
    """)
    for ident, variant, barcode, name, count in cr.fetchall():
        key = f'barcode:{barcode}' if barcode else f'name:{name}'
        if count > 1:
            key = f'duplicate:{ident}:{key}'
        value = uuid.uuid5(uuid.UUID(variant), key)
        cr.execute('UPDATE product_packaging SET sync_uuid = %s WHERE id = %s', (str(value), ident))


class ProductPackagingSync(models.Model):
    _inherit = 'product.packaging'

    sync_uuid = fields.Char(copy=False, readonly=True, index=True)
    _sql_constraints = [
        ('central_pack_uuid_unique', 'unique(sync_uuid)', 'Packaging UUID must be unique.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        records = super().create(vals_list)
        Change = self.env['central.sync.change']
        for tmpl in records.mapped('product_id.product_tmpl_id'):
            Change._log_change(
                'product.template',
                _ensure_uuid(tmpl),
                res_id=tmpl.id,
                company_id=tmpl.company_id.id if tmpl.company_id else False,
            )
        return records

    def write(self, vals):
        res = super().write(vals)
        Change = self.env['central.sync.change']
        for tmpl in self.mapped('product_id.product_tmpl_id'):
            Change._log_change(
                'product.template',
                _ensure_uuid(tmpl),
                res_id=tmpl.id,
                company_id=tmpl.company_id.id if tmpl.company_id else False,
            )
        return res

    def unlink(self):
        tmpls = self.mapped('product_id.product_tmpl_id')
        res = super().unlink()
        Change = self.env['central.sync.change']
        for tmpl in tmpls:
            Change._log_change(
                'product.template',
                _ensure_uuid(tmpl),
                res_id=tmpl.id,
                company_id=tmpl.company_id.id if tmpl.company_id else False,
            )
        return res


class ProductTemplateAttributeValueSync(models.Model):
    _inherit = 'product.template.attribute.value'

    def write(self, vals):
        if sync_role() == 'till' and not (
            self.env.context.get('central_to_till_applying')
            or self.env.context.get('install_mode')
            or self.env.context.get('module')
        ) and 'price_extra' in vals:
            raise UserError(
                'Variant price extra is managed on Central and cannot be edited locally on the Till.'
            )
        res = super().write(vals)
        if 'price_extra' in vals or 'ptav_active' in vals:
            Change = self.env['central.sync.change']
            for tmpl in self.mapped('product_tmpl_id'):
                Change._log_change(
                    'product.template',
                    _ensure_uuid(tmpl),
                    res_id=tmpl.id,
                    company_id=tmpl.company_id.id if tmpl.company_id else False,
                )
        return res
