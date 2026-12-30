from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    zv_product_discount = fields.Float(string="Product Disc.%", digits="Discount", readonly=True)
    zv_manual_discount = fields.Float(string="Manual Disc.%", digits="Discount", readonly=True)
