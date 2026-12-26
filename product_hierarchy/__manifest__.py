{
    'name': 'Product Hierarchy',
    'summary': 'Dynamic 5-level product classification hierarchy (Division > Department > Category > Subcategory > Product Name)',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['product', 'stock'],
    'data': [
        'security/ir.model.access.csv',
        'views/product_hierarchy_views.xml',
        'views/product_template_views.xml',
    ],
    'installable': True,
}
