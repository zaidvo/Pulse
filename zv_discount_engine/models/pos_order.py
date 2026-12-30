from odoo import api, fields, models
from odoo.tools import float_compare

SPLIT = ("zv_product_discount", "zv_manual_discount")


class PosOrderLine(models.Model):
    _inherit = "pos.order.line"

    # "discount" stays the combined total, so price, tax and accounting are unchanged.
    zv_product_discount = fields.Float(string="Product Disc.%", digits="Discount", readonly=True)
    zv_manual_discount = fields.Float(string="Manual Disc.%", digits="Discount", readonly=True)

    @api.model
    def _load_pos_data_fields(self, config_id):
        return super()._load_pos_data_fields(config_id) + list(SPLIT)

    def write(self, vals):
        # If only the total is edited elsewhere, the old split is no longer true.
        if "discount" in vals and not set(SPLIT) & set(vals):
            changed = self.filtered(
                lambda l: float_compare(l.discount, vals["discount"] or 0.0, precision_digits=2)
            )
            if changed:
                super(PosOrderLine, changed).write(dict.fromkeys(SPLIT, 0.0))
        return super().write(vals)


class PosOrder(models.Model):
    _inherit = "pos.order"

    def _get_invoice_lines_values(self, line_values, pos_order_line):
        values = super()._get_invoice_lines_values(line_values, pos_order_line)
        values.update({name: pos_order_line[name] for name in SPLIT})
        return values
