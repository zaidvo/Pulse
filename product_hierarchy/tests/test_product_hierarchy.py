from odoo.exceptions import ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestProductHierarchy(TransactionCase):

    def setUp(self):
        super().setUp()
        self.div_apparel = self.env['product.division'].create({'name': 'Apparel'})
        self.div_footwear = self.env['product.division'].create({'name': 'Footwear'})

        self.dept_bottom = self.env['product.department'].create({
            'name': 'Bottomwear', 'division_id': self.div_apparel.id,
        })
        self.dept_top = self.env['product.department'].create({
            'name': 'Topwear', 'division_id': self.div_apparel.id,
        })
        self.dept_casual_fw = self.env['product.department'].create({
            'name': 'Casual Footwear', 'division_id': self.div_footwear.id,
        })

        self.cat_jeans = self.env['product.custom.category'].create({
            'name': 'Jeans', 'department_id': self.dept_bottom.id,
        })
        self.cat_hoodies = self.env['product.custom.category'].create({
            'name': 'Hoodies', 'department_id': self.dept_top.id,
        })
        self.cat_sneakers = self.env['product.custom.category'].create({
            'name': 'Sneakers', 'department_id': self.dept_casual_fw.id,
        })

        self.sub_baggy = self.env['product.subcategory'].create({
            'name': 'Baggy Jeans', 'category_id': self.cat_jeans.id,
        })
        self.sub_pullover = self.env['product.subcategory'].create({
            'name': 'Pullover Hoodies', 'category_id': self.cat_hoodies.id,
        })

    def test_related_fields_and_valid_product(self):
        self.assertEqual(self.cat_jeans.division_id, self.div_apparel)
        self.assertEqual(self.sub_baggy.department_id, self.dept_bottom)
        self.assertEqual(self.sub_baggy.division_id, self.div_apparel)

        tmpl = self.env['product.template'].create({
            'name': "Men's Black Baggy Denim",
            'division_id': self.div_apparel.id,
            'department_id': self.dept_bottom.id,
            'custom_category_id': self.cat_jeans.id,
            'subcategory_id': self.sub_baggy.id,
        })
        self.assertEqual(tmpl.subcategory_id, self.sub_baggy)
        # Accessible via variant too, and standard name / categ_id remain intact.
        self.assertEqual(tmpl.product_variant_id.division_id, self.div_apparel)
        self.assertTrue(tmpl.categ_id)

    def test_cascading_onchange_resets(self):
        with Form(self.env['product.template'], view='product.product_template_only_form_view') as f:
            f.name = 'Cascade Test Item'
            f.division_id = self.div_apparel
            f.department_id = self.dept_bottom
            f.custom_category_id = self.cat_jeans
            f.subcategory_id = self.sub_baggy

            # Changing Category clears Subcategory
            f.custom_category_id = self.env['product.custom.category']
            self.assertFalse(f.subcategory_id)

            # Re-select and change Department -> clears Category & Subcategory
            f.custom_category_id = self.cat_jeans
            f.subcategory_id = self.sub_baggy
            f.department_id = self.dept_top
            self.assertFalse(f.custom_category_id)
            self.assertFalse(f.subcategory_id)

            # Re-select under Topwear and change Division -> clears Department, Category & Subcategory
            f.custom_category_id = self.cat_hoodies
            f.subcategory_id = self.sub_pullover
            f.division_id = self.div_footwear
            self.assertFalse(f.department_id)
            self.assertFalse(f.custom_category_id)
            self.assertFalse(f.subcategory_id)

    def test_hierarchy_constraints_reject_mismatches(self):
        # Department does not belong to Division
        with self.assertRaises(ValidationError):
            self.env['product.template'].create({
                'name': 'Bad Dept',
                'division_id': self.div_footwear.id,
                'department_id': self.dept_bottom.id,
            })

        # Category does not belong to Department
        with self.assertRaises(ValidationError):
            self.env['product.template'].create({
                'name': 'Bad Cat',
                'division_id': self.div_apparel.id,
                'department_id': self.dept_top.id,
                'custom_category_id': self.cat_jeans.id,
            })

        # Subcategory does not belong to Category
        with self.assertRaises(ValidationError):
            self.env['product.template'].create({
                'name': 'Bad Subcat',
                'division_id': self.div_apparel.id,
                'department_id': self.dept_bottom.id,
                'custom_category_id': self.cat_jeans.id,
                'subcategory_id': self.sub_pullover.id,
            })

        # Child set without parent
        with self.assertRaises(ValidationError):
            self.env['product.template'].create({
                'name': 'Orphan Subcat',
                'subcategory_id': self.sub_baggy.id,
            })
