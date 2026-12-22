"""Inventory snapshot fields on Till/Central, native Till quant sync, POS loading, and negative stock alerts."""
import os

from odoo import api, fields, models

from .sync_change import _ensure_uuid, sync_role


class ProductTemplateStockSnapshot(models.Model):
    _inherit = 'product.template'

    central_qty_available = fields.Float(
        string='Central On Hand',
        compute='_compute_template_central_stock',
        help='Sum of Central On Hand across variants for this shop warehouse.',
    )
    pending_sync_qty = fields.Float(
        string='Pending Unsynced Sales Qty',
        compute='_compute_template_central_stock',
        help='Quantity sold locally on this Till that has not yet been acknowledged by Central.',
    )
    effective_qty_available = fields.Float(
        string='Effective Available',
        compute='_compute_template_central_stock',
        help='Central On Hand minus Pending Unsynced Local Sales.',
    )

    def _compute_template_central_stock(self):
        for tmpl in self:
            variants = tmpl.product_variant_ids
            if sync_role() == 'till':
                tmpl.central_qty_available = sum(variants.mapped('central_qty_available'))
                tmpl.pending_sync_qty = sum(variants.mapped('pending_sync_qty'))
                tmpl.effective_qty_available = sum(variants.mapped('effective_qty_available'))
            else:
                tmpl.central_qty_available = tmpl.qty_available
                tmpl.pending_sync_qty = 0.0
                tmpl.effective_qty_available = tmpl.qty_available


class ProductStockSnapshot(models.Model):
    _inherit = 'product.product'

    central_qty_available = fields.Float(
        string='Central On Hand',
        readonly=True,
        default=0.0,
        help='Latest on-hand quantity synced from Central for this shop warehouse.',
    )
    pending_sync_qty = fields.Float(
        string='Pending Unsynced Sales Qty',
        compute='_compute_effective_qty_available',
        help='Quantity sold locally on this Till that has not yet been acknowledged by Central.',
    )
    effective_qty_available = fields.Float(
        string='Effective Available',
        compute='_compute_effective_qty_available',
        help='Central On Hand minus Pending Unsynced Local Sales.',
    )

    @api.model
    def _load_pos_data_fields(self, config_id):
        fields_list = super()._load_pos_data_fields(config_id)
        for fname in ('central_qty_available', 'effective_qty_available'):
            if fname not in fields_list:
                fields_list.append(fname)
        return fields_list

    def _compute_effective_qty_available(self):
        pending_map = {}
        if sync_role() == 'till' and self.ids:
            origin = os.environ.get('POS_SYNC_CONFIG')
            domain = [('kind', '=', 'sale'), ('state', 'in', ('pending', 'review'))]
            if origin:
                domain.append(('origin', '=', str(origin)))
            stages = self.env['pos.sync.stage'].sudo().search(domain)
            orders = stages.mapped('order_id')
            for line in orders.mapped('lines'):
                if line.product_id.id in self.ids:
                    pending_map[line.product_id.id] = (
                        pending_map.get(line.product_id.id, 0.0) + float(line.qty)
                    )
        for prod in self:
            pending = pending_map.get(prod.id, 0.0)
            prod.pending_sync_qty = pending
            if sync_role() == 'till':
                prod.effective_qty_available = prod.central_qty_available - pending
            else:
                prod.effective_qty_available = prod.qty_available

    def _sync_till_local_quant(self):
        """Mirror Central snapshot (minus pending local sales) into Till's native WH/Stock quant
        using Odoo's inventory adjustment so every sync correction creates a real stock.move."""
        if sync_role() != 'till':
            return
        cfg_id = os.environ.get('POS_SYNC_CONFIG')
        if not cfg_id:
            return
        cfg = self.env['pos.config'].sudo().browse(int(cfg_id)).exists()
        if not cfg or not cfg.picking_type_id or not cfg.picking_type_id.default_location_src_id:
            return
        loc = cfg.picking_type_id.default_location_src_id
        Quant = self.env['stock.quant'].sudo().with_context(
            central_to_till_applying=True,
            central_to_till_skip_log=True,
        )
        for prod in self.sudo():
            if prod.type != 'consu' or not getattr(prod, 'is_storable', False):
                continue
            target_qty = float(prod.central_qty_available - prod.pending_sync_qty)
            prod_loc = prod.with_context(location=loc.id)
            prod_loc.invalidate_recordset(['qty_available'])
            current_qty = float(prod_loc.qty_available)
            delta = target_qty - current_qty
            if abs(delta) > 1e-6:
                quant = Quant.search([
                    ('product_id', '=', prod.id),
                    ('location_id', '=', loc.id),
                    ('lot_id', '=', False),
                    ('package_id', '=', False),
                    ('owner_id', '=', False),
                ], limit=1)
                if quant:
                    quant.with_context(inventory_mode=True).write({
                        'inventory_quantity': target_qty,
                    })
                else:
                    quant = Quant.with_context(inventory_mode=True).create({
                        'product_id': prod.id,
                        'location_id': loc.id,
                        'inventory_quantity': target_qty,
                    })
                quant.with_context(
                    inventory_name=f'Central -> Till Stock Sync ({current_qty:g} -> {target_qty:g})'
                ).action_apply_inventory()


class StockQuantSync(models.Model):
    _inherit = 'stock.quant'

    def _log_central_stock_changes(self):
        if sync_role() != 'central':
            return
        if self.env.context.get('install_mode') or self.env.context.get('central_to_till_skip_log'):
            return

        Change = self.env['central.sync.change'].sudo()
        Alert = self.env['central.stock.alert'].sudo()

        pos_locations = set(
            self.env['pos.config'].sudo().search([('active', '=', True)])
            .mapped('picking_type_id.default_location_src_id').ids
        )

        for quant in self:
            if not quant.product_id or quant.location_id.usage != 'internal':
                continue
            prod = quant.product_id
            Change._log_change(
                'stock.quant',
                _ensure_uuid(prod),
                res_id=prod.id,
                company_id=quant.company_id.id if quant.company_id else False,
                location_id=quant.location_id.id,
            )
            # Never block a sale; raise or update a Negative Stock Alert if qty < 0 in a POS location
            if quant.location_id.id in pos_locations:
                self.env.flush_all()
                prod_at_loc = prod.with_context(location=quant.location_id.id)
                prod_at_loc.invalidate_recordset(['qty_available'])
                live_qty = float(prod_at_loc.qty_available)
                origin_device = self.env.context.get('central_stock_origin') or 'Central'
                existing = Alert.search([
                    ('product_id', '=', prod.id),
                    ('location_id', '=', quant.location_id.id),
                    ('state', '=', 'open'),
                ], limit=1)
                if live_qty < 0:
                    if existing:
                        existing.write({
                            'quantity': live_qty,
                            'origin_device': origin_device,
                        })
                    else:
                        Alert.create({
                            'product_id': prod.id,
                            'location_id': quant.location_id.id,
                            'quantity': live_qty,
                            'origin_device': origin_device,
                            'state': 'open',
                            'note': f'Stock went negative in POS location (source: {origin_device}); recount and adjust on Central.',
                        })
                elif existing:
                    existing.write({'quantity': live_qty, 'state': 'resolved'})

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._log_central_stock_changes()
        return records

    def write(self, vals):
        res = super().write(vals)
        if 'quantity' in vals or 'inventory_quantity' in vals:
            self._log_central_stock_changes()
        return res
