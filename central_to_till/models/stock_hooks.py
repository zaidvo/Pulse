"""Central-only negative stock alerts. No stock levels are sent to tills."""
from odoo import api, models

from .sync_change import sync_role


class StockAlertMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        ids = super()._visible_menu_ids(debug)
        if sync_role() == 'central':
            return ids
        alert = self.env.ref('central_to_till.menu_central_stock_alert', raise_if_not_found=False)
        return ids - {alert.id} if alert else ids


class CentralStockAlerts(models.Model):
    _inherit = 'stock.quant'

    def _check_central_stock_alerts(self):
        if sync_role() != 'central':
            return
        if self.env.context.get('install_mode') or self.env.context.get('central_to_till_skip_log'):
            return

        Alert = self.env['central.stock.alert'].sudo()

        pos_locations = set(
            self.env['pos.config'].sudo().search([('active', '=', True)])
            .mapped('picking_type_id.default_location_src_id').ids
        )

        for quant in self:
            if not quant.product_id or quant.location_id.usage != 'internal':
                continue
            prod = quant.product_id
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
        records._check_central_stock_alerts()
        return records

    def write(self, vals):
        res = super().write(vals)
        if 'quantity' in vals or 'inventory_quantity' in vals:
            self._check_central_stock_alerts()
        return res
