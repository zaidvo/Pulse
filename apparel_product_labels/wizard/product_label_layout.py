from odoo import _, fields, models
from odoo.exceptions import UserError

INCH_TO_MM = 25.4
MIN_LABEL_MM = 20.0
MAX_LABEL_MM = 500.0


class ProductLabelLayout(models.TransientModel):
    _inherit = 'product.label.layout'

    print_format = fields.Selection(
        selection_add=[('custom_print', 'Custom Print (Dynamic Size)')],
        ondelete={'custom_print': 'set default'},
    )
    apparel_size_unit = fields.Selection(
        [
            ('in', 'Inches (in)'),
            ('mm', 'Millimeters (mm)'),
        ],
        string='Size Unit',
        default='in',
        required=True,
    )
    apparel_label_width = fields.Float(
        string='Label Width',
        default=5.0,
        digits=(6, 2),
    )
    apparel_label_height = fields.Float(
        string='Label Height',
        default=2.0,
        digits=(6, 2),
    )

    def _get_apparel_dimensions_mm(self):
        self.ensure_one()
        width = self.apparel_label_width or 0.0
        height = self.apparel_label_height or 0.0
        if width <= 0 or height <= 0:
            raise UserError(_('Label Width and Label Height must be greater than 0.'))
        factor = INCH_TO_MM if self.apparel_size_unit == 'in' else 1.0
        width_mm = round(width * factor, 2)
        height_mm = round(height * factor, 2)
        if not (MIN_LABEL_MM <= width_mm <= MAX_LABEL_MM) or not (MIN_LABEL_MM <= height_mm <= MAX_LABEL_MM):
            raise UserError(_(
                'Label dimensions must be between 20 mm (0.8 in) and 500 mm (19.7 in). '
                'Entered: %(w).2f mm x %(h).2f mm.',
                w=width_mm,
                h=height_mm,
            ))
        return width_mm, height_mm

    def _prepare_report_data(self):
        report_name, data = super()._prepare_report_data()
        if self.print_format == 'custom_print':
            width_mm, height_mm = self._get_apparel_dimensions_mm()
            report_name = 'apparel_product_labels.action_report_apparel_product_label'
            data['price_included'] = True
            data['label_width_mm'] = width_mm
            data['label_height_mm'] = height_mm
        return report_name, data
