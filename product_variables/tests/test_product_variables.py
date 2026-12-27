from odoo.tests import Form, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestProductVariables(TransactionCase):

    def test_reference_computed_on_create_and_write(self):
        tmpl = self.env['product.template'].create({
            'name': 'Mens Baggy Denim',
            'style_code': 'ZAD-M-001',
            'size': '32',
            'product_color': 'Black',
            'season': 'winter',
            'gender': 'male',
            'brand': 'ZARA',
        })
        self.assertEqual(tmpl.default_code, 'ZAD-M-001-32-BLK')
        self.assertEqual(tmpl.product_variant_id.default_code, 'ZAD-M-001-32-BLK')

        # Recompute on write to Color, Size, Style Code
        tmpl.write({'product_color': 'Light Blue'})
        self.assertEqual(tmpl.default_code, 'ZAD-M-001-32-LBL')
        self.assertEqual(tmpl.product_variant_id.default_code, 'ZAD-M-001-32-LBL')

        tmpl.write({'size': '34', 'product_color': 'Ochre'})
        self.assertEqual(tmpl.default_code, 'ZAD-M-001-34-OCH')
        self.assertEqual(tmpl.product_variant_id.default_code, 'ZAD-M-001-34-OCH')

        # Recompute when written through product.product
        tmpl.product_variant_id.write({'style_code': 'DRF-02', 'product_color': 'Navy Blue'})
        self.assertEqual(tmpl.default_code, 'DRF-02-34-NVY')
        self.assertEqual(tmpl.product_variant_id.default_code, 'DRF-02-34-NVY')

    def test_missing_values_handled_gracefully(self):
        empty = self.env['product.template'].create({'name': 'Plain Item'})
        self.assertFalse(empty.default_code)
        self.assertFalse(empty.product_variant_id.default_code)

        only_style = self.env['product.template'].create({
            'name': 'Style Only', 'style_code': 'ST-100',
        })
        self.assertEqual(only_style.default_code, 'ST-100')

        no_size = self.env['product.template'].create({
            'name': 'No Size', 'style_code': 'ST-100', 'product_color': 'White',
        })
        self.assertEqual(no_size.default_code, 'ST-100-WHT')

        no_color = self.env['product.template'].create({
            'name': 'No Color', 'style_code': 'ST-100', 'size': 'XL',
        })
        self.assertEqual(no_color.default_code, 'ST-100-XL')

        # Clearing all fields clears reference cleanly without error
        no_color.write({'style_code': False, 'size': False, 'product_color': False})
        self.assertFalse(no_color.default_code)
        self.assertFalse(no_color.product_variant_id.default_code)

    def test_live_form_onchange_and_readonly(self):
        with Form(self.env['product.template'], view='product.product_template_only_form_view') as f:
            f.name = 'Form Test Hoodie'
            f.style_code = 'ZAD-M-001'
            self.assertEqual(f.default_code, 'ZAD-M-001')
            f.size = '32'
            self.assertEqual(f.default_code, 'ZAD-M-001-32')
            f.product_color = 'Black'
            self.assertEqual(f.default_code, 'ZAD-M-001-32-BLK')
            # Reference is strictly read-only in the UI form
            with self.assertRaises(AssertionError):
                f.default_code = 'MANUAL-OVERRIDE'
        tmpl = f.save()
        self.assertEqual(tmpl.default_code, 'ZAD-M-001-32-BLK')
        self.assertEqual(tmpl.product_variant_id.default_code, 'ZAD-M-001-32-BLK')
