{
    'name': 'Central to Till Sync',
    'summary': 'Sync the product catalog to tills and monitor negative stock on Central.',
    'version': '18.0.1.8.0',
    'category': 'Sales/Point of Sale',
    'author': 'zaidV',
    'license': 'LGPL-3',
    'depends': ['point_of_sale', 'stock', 'pos_sync'],
    'data': [
        'security/ir.model.access.csv',
        'views/sync_views.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
}
