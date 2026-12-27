import re

from odoo import api, fields, models

COLOR_CODES = {
    'black': 'BLK',
    'white': 'WHT',
    'off white': 'OFW',
    'off-white': 'OFW',
    'cream': 'CRM',
    'ivory': 'IVR',
    'beige': 'BGE',
    'khaki': 'KHK',
    'tan': 'TAN',
    'camel': 'CML',
    'brown': 'BRN',
    'chocolate': 'CHC',
    'coffee': 'CFE',
    'grey': 'GRY',
    'gray': 'GRY',
    'charcoal': 'CHR',
    'silver': 'SLV',
    'blue': 'BLU',
    'navy': 'NVY',
    'navy blue': 'NVY',
    'dark blue': 'DBL',
    'light blue': 'LBL',
    'sky blue': 'SKY',
    'royal blue': 'RBL',
    'denim': 'DNM',
    'indigo': 'IND',
    'teal': 'TEL',
    'turquoise': 'TRQ',
    'cyan': 'CYN',
    'red': 'RED',
    'maroon': 'MRN',
    'burgundy': 'BRG',
    'crimson': 'CRS',
    'wine': 'WNE',
    'pink': 'PNK',
    'peach': 'PCH',
    'coral': 'CRL',
    'magenta': 'MGT',
    'rose': 'RSE',
    'orange': 'ORG',
    'rust': 'RST',
    'yellow': 'YLW',
    'mustard': 'MST',
    'gold': 'GLD',
    'green': 'GRN',
    'olive': 'OLV',
    'dark green': 'DGR',
    'light green': 'LGR',
    'mint': 'MNT',
    'emerald': 'EMR',
    'lime': 'LME',
    'sage': 'SGE',
    'purple': 'PRP',
    'violet': 'VLT',
    'lavender': 'LAV',
    'lilac': 'LLC',
    'plum': 'PLM',
    'mix': 'MIX',
    'multi': 'MLT',
    'multicolor': 'MLT',
    'multi color': 'MLT',
}


def _color_to_code(color):
    if not color:
        return ''
    normalized = re.sub(r'\s+', ' ', color.strip().lower())
    if normalized in COLOR_CODES:
        return COLOR_CODES[normalized]
    cleaned = re.sub(r'[^A-Za-z0-9]', '', color)
    return cleaned[:3].upper()


def _build_reference(style_code, size, product_color):
    parts = []
    if style_code and style_code.strip():
        parts.append(re.sub(r'\s+', '-', style_code.strip().upper()))
    if size and size.strip():
        parts.append(re.sub(r'\s+', '-', size.strip().upper()))
    color_code = _color_to_code(product_color)
    if color_code:
        parts.append(color_code)
    return '-'.join(parts) if parts else False


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    season = fields.Selection(
        [
            ('summer', 'Summer'),
            ('winter', 'Winter'),
            ('autumn', 'Autumn'),
            ('spring', 'Spring'),
        ],
        string='Season',
        index=True,
    )
    gender = fields.Selection(
        [
            ('male', 'Male'),
            ('female', 'Female'),
        ],
        string='Gender',
        index=True,
    )
    brand = fields.Char(string='Brand', index=True)
    style_code = fields.Char(string='Style Code', index=True)
    size = fields.Char(string='Size', index=True)
    # Named product_color so we do not collide with Odoo's built-in integer `color` (Color Index).
    product_color = fields.Char(string='Color', index=True)

    default_code = fields.Char(
        string='Internal Reference',
        compute='_compute_default_code',
        inverse=False,
        store=True,
        readonly=True,
    )

    @api.depends('style_code', 'size', 'product_color')
    def _compute_default_code(self):
        for template in self:
            template.default_code = _build_reference(
                template.style_code, template.size, template.product_color
            )

    @api.onchange('style_code', 'size', 'product_color')
    def _onchange_product_variables_reference(self):
        for template in self:
            template.default_code = _build_reference(
                template.style_code, template.size, template.product_color
            )


class ProductProduct(models.Model):
    _inherit = 'product.product'

    default_code = fields.Char(
        string='Internal Reference',
        compute='_compute_default_code',
        store=True,
        readonly=True,
        index=True,
    )

    @api.depends('product_tmpl_id.style_code', 'product_tmpl_id.size', 'product_tmpl_id.product_color')
    def _compute_default_code(self):
        for product in self:
            product.default_code = _build_reference(
                product.style_code, product.size, product.product_color
            )

    @api.onchange('style_code', 'size', 'product_color')
    def _onchange_product_variables_reference(self):
        for product in self:
            product.default_code = _build_reference(
                product.style_code, product.size, product.product_color
            )
