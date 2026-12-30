from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    _inherit = "product.template"

    zv_pos_discount = fields.Float(
        string="Product Discount %",
        digits="Discount",
        help="Applied automatically when the product is added to a POS order.",
    )

    @api.constrains("zv_pos_discount")
    def _check_zv_pos_discount(self):
        if any(not 0 <= p.zv_pos_discount <= 100 for p in self):
            raise ValidationError(_("Product Discount must be between 0 and 100."))


class ProductProduct(models.Model):
    _inherit = "product.product"

    @api.model
    def _load_pos_data_fields(self, config_id):
        return super()._load_pos_data_fields(config_id) + ["zv_pos_discount"]
