from odoo import models

DEFAULT_WIDTH_MM = 127.0
DEFAULT_HEIGHT_MM = 50.8


def _compute_layout_metrics(width_mm, height_mm):
    width_mm = float(width_mm or DEFAULT_WIDTH_MM)
    height_mm = float(height_mm or DEFAULT_HEIGHT_MM)
    is_portrait = height_mm > width_mm * 1.05

    # Keep container slightly under the physical PDF height to prevent wkhtmltopdf blank overflow pages
    page_height_mm = max(height_mm - 0.8, 15.0)
    min_dim = min(width_mm, height_mm)

    if is_portrait:
        scale = min(width_mm / 60.0, height_mm / 115.0)
        scale = max(0.55, min(scale, 2.5))
    else:
        scale = min(width_mm / 127.0, height_mm / 50.8)
        scale = max(0.45, min(scale, 2.5))

    outer_pad_v = round(max(0.8, min(2.5, min_dim * 0.03)), 2)
    outer_pad_h = round(max(1.0, min(3.0, min_dim * 0.04)), 2)
    border_w = round(max(0.45, min(1.4, 0.9 * scale)), 2)
    border_r = round(max(1.5, min(6.0, 3.5 * scale)), 2)
    inner_pad_v = round(max(0.6, min(3.0, 1.0 * scale)), 2)
    inner_pad_h = round(max(1.2, min(5.0, 2.5 * scale)), 2)

    inner_w = max(width_mm - 2 * (outer_pad_h + border_w + inner_pad_h), 12.0)
    inner_h = max(page_height_mm - 2 * (outer_pad_v + border_w + inner_pad_v), 12.0)

    if is_portrait:
        barcode_w = round(min(inner_w * 0.90, 90.0 * scale), 1)
        barcode_h = round(max(7.0, min(inner_h * 0.17, 22.0 * scale)), 1)
        price_col_w = 0.0
    else:
        barcode_w = round(min(inner_w * 0.72, 85.0 * scale), 1)
        barcode_h = round(max(5.5, min(inner_h * 0.22, 18.0 * scale)), 1)
        price_col_w = round(min(inner_w * 0.34, max(22.0, 36.0 * scale)), 1)

    return {
        'width_mm': round(width_mm, 2),
        'height_mm': round(height_mm, 2),
        'page_height_mm': round(page_height_mm, 2),
        'is_portrait': is_portrait,
        'outer_pad_v': outer_pad_v,
        'outer_pad_h': outer_pad_h,
        'border_w': border_w,
        'border_r': border_r,
        'inner_pad_v': inner_pad_v,
        'inner_pad_h': inner_pad_h,
        'brand_h': round(max(3.2, 4.8 * scale), 2),
        'brand_pt': round(max(6.0, 9.0 * scale), 1),
        'name_pt': round(max(7.5, (12.0 if is_portrait else 13.0) * scale), 1),
        'fact_pt': round(max(5.0, (8.0 if is_portrait else 7.0) * scale), 1),
        'desc_pt': round(max(4.8, (7.2 if is_portrait else 6.5) * scale), 1),
        'price_pt': round(max(7.5, (13.0 if is_portrait else 14.0) * scale), 1),
        'price_pad_v': round(max(0.6, 1.2 * scale), 2),
        'price_pad_h': round(max(1.2, 2.5 * scale), 2),
        'price_r': round(max(1.2, 2.5 * scale), 2),
        'price_col_w': price_col_w,
        'barcode_w': barcode_w,
        'barcode_h': barcode_h,
        'barcode_pt': round(max(6.0, 11.0 * scale), 1),
        'rule_w': round(max(0.35, 0.4 * scale), 2),
        'gap_sm': round(max(0.4, 0.8 * scale), 2),
        'gap_md': round(max(0.8, (2.2 if is_portrait else 0.8) * scale), 2),
        'barcode_img_style': f'width:{barcode_w}mm;height:{barcode_h}mm',
    }


class ApparelProductLabelReport(models.AbstractModel):
    _name = 'report.apparel_product_labels.report_apparel_product_label'
    _description = 'Apparel Product Label Report'

    def _get_report_values(self, docids, data=None):
        data = data or {}
        values = self.env['report.product.report_producttemplatelabel2x7']._get_report_values(docids, data)
        if values.get('quantity'):
            values['quantity'] = dict(reversed(list(values['quantity'].items())))
        values['label_company_name'] = 'ZAD'
        values['layout'] = _compute_layout_metrics(
            data.get('label_width_mm', DEFAULT_WIDTH_MM),
            data.get('label_height_mm', DEFAULT_HEIGHT_MM),
        )
        return values
