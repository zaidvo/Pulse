{
    'name': 'PrismifyCore-POS Branding',
    'summary': 'Replace Odoo branding and logos across UI, POS, receipts, emails, and reports with PrismifyCore-POS',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['web', 'mail', 'point_of_sale'],
    'data': [
        'views/branding_templates.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'prismify_branding/static/src/js/branding_backend.js',
            'prismify_branding/static/src/xml/branding_backend.xml',
        ],
        'point_of_sale._assets_pos': [
            'prismify_branding/static/src/js/branding_pos.js',
            'prismify_branding/static/src/xml/branding_pos.xml',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'installable': True,
}
