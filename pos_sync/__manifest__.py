{
    'name': 'POS Sync | Retail pilot',
    'description': 'Upload local retail sales to a central Odoo POS session.',
    'version': '18.0.24.0.0',
    'assets': {
        'point_of_sale._assets_pos': [
            'pos_sync/static/src/receipt_code.js',
            'pos_sync/static/src/sync_status.js',
            'pos_sync/static/src/sync_status.xml',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'data': ['cron.xml', 'sync_key.xml'],
    'license': 'LGPL-3',
    'depends': ['point_of_sale'],
    'installable': True,
}
