{
    'name': 'Central to Till Sync',
    'summary': 'Phase 1: Sync products, prices, details, variants, categories, taxes, and shop inventory from Central to Till.',
    'version': '18.0.1.0.0',
    'category': 'Sales/Point of Sale',
    'author': 'zaidV',
    'license': 'LGPL-3',
    'depends': ['point_of_sale', 'stock', 'pos_sync'],
    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/sync_views.xml',
    ],
    'assets': {
        'point_of_sale._assets_pos': [
            'central_to_till/static/src/xml/pos_stock_badge.xml',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
}
