from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    division_id = fields.Many2one(
        'product.division',
        string='Product Division',
        index=True,
    )
    department_id = fields.Many2one(
        'product.department',
        string='Product Department',
        domain="[('division_id', '=', division_id)]",
        index=True,
    )
    custom_category_id = fields.Many2one(
        'product.custom.category',
        string='Product Category',
        domain="[('department_id', '=', department_id)]",
        index=True,
    )
    subcategory_id = fields.Many2one(
        'product.subcategory',
        string='Product Subcategory',
        domain="[('category_id', '=', custom_category_id)]",
        index=True,
    )

    @api.onchange('division_id')
    def _onchange_division_id(self):
        self.department_id = False
        self.custom_category_id = False
        self.subcategory_id = False

    @api.onchange('department_id')
    def _onchange_department_id(self):
        self.custom_category_id = False
        self.subcategory_id = False

    @api.onchange('custom_category_id')
    def _onchange_custom_category_id(self):
        self.subcategory_id = False

    @api.constrains('division_id', 'department_id', 'custom_category_id', 'subcategory_id')
    def _check_product_hierarchy(self):
        for product in self:
            if product.department_id:
                if not product.division_id or product.department_id.division_id != product.division_id:
                    raise ValidationError(_(
                        "Product Department '%(dept)s' does not belong to Product Division '%(div)s'.",
                        dept=product.department_id.display_name,
                        div=product.division_id.display_name or '-',
                    ))
            if product.custom_category_id:
                if not product.department_id or product.custom_category_id.department_id != product.department_id:
                    raise ValidationError(_(
                        "Product Category '%(cat)s' does not belong to Product Department '%(dept)s'.",
                        cat=product.custom_category_id.display_name,
                        dept=product.department_id.display_name or '-',
                    ))
            if product.subcategory_id:
                if not product.custom_category_id or product.subcategory_id.category_id != product.custom_category_id:
                    raise ValidationError(_(
                        "Product Subcategory '%(sub)s' does not belong to Product Category '%(cat)s'.",
                        sub=product.subcategory_id.display_name,
                        cat=product.custom_category_id.display_name or '-',
                    ))
