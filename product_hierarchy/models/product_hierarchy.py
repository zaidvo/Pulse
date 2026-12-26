from odoo import fields, models


class ProductDivision(models.Model):
    _name = 'product.division'
    _description = 'Product Division'
    _order = 'name'

    name = fields.Char(string='Division Name', required=True, index=True)
    active = fields.Boolean(default=True)
    department_ids = fields.One2many(
        'product.department',
        'division_id',
        string='Departments',
    )

    _sql_constraints = [
        ('name_uniq', 'unique(name)', 'Product Division name must be unique.'),
    ]


class ProductDepartment(models.Model):
    _name = 'product.department'
    _description = 'Product Department'
    _order = 'division_id, name'

    name = fields.Char(string='Department Name', required=True, index=True)
    division_id = fields.Many2one(
        'product.division',
        string='Product Division',
        required=True,
        ondelete='restrict',
        index=True,
    )
    active = fields.Boolean(default=True)
    category_ids = fields.One2many(
        'product.custom.category',
        'department_id',
        string='Categories',
    )

    _sql_constraints = [
        (
            'division_name_uniq',
            'unique(division_id, name)',
            'Department name must be unique within a Product Division.',
        ),
    ]


class ProductCustomCategory(models.Model):
    _name = 'product.custom.category'
    _description = 'Product Category (Hierarchy)'
    _order = 'division_id, department_id, name'

    name = fields.Char(string='Category Name', required=True, index=True)
    department_id = fields.Many2one(
        'product.department',
        string='Product Department',
        required=True,
        ondelete='restrict',
        index=True,
    )
    division_id = fields.Many2one(
        'product.division',
        string='Product Division',
        related='department_id.division_id',
        store=True,
        readonly=True,
        index=True,
    )
    active = fields.Boolean(default=True)
    subcategory_ids = fields.One2many(
        'product.subcategory',
        'category_id',
        string='Subcategories',
    )

    _sql_constraints = [
        (
            'department_name_uniq',
            'unique(department_id, name)',
            'Category name must be unique within a Product Department.',
        ),
    ]


class ProductSubcategory(models.Model):
    _name = 'product.subcategory'
    _description = 'Product Subcategory'
    _order = 'division_id, department_id, category_id, name'

    name = fields.Char(string='Subcategory Name', required=True, index=True)
    category_id = fields.Many2one(
        'product.custom.category',
        string='Product Category',
        required=True,
        ondelete='restrict',
        index=True,
    )
    department_id = fields.Many2one(
        'product.department',
        string='Product Department',
        related='category_id.department_id',
        store=True,
        readonly=True,
        index=True,
    )
    division_id = fields.Many2one(
        'product.division',
        string='Product Division',
        related='department_id.division_id',
        store=True,
        readonly=True,
        index=True,
    )
    active = fields.Boolean(default=True)

    _sql_constraints = [
        (
            'category_name_uniq',
            'unique(category_id, name)',
            'Subcategory name must be unique within a Product Category.',
        ),
    ]
