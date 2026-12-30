{
    'name': 'POS Receipt Design',
    'version': '18.0.1.0.5',
    'category': 'Point of Sale',
    'live_test_url': 'https://www.youtube.com/watch?v=sHQUam5F5Qs',
    'summary': "POS Receipt, Receipt Design, POS Receipt Template, Design "
               "Report, Custom Receipt, POS Report, Customise Receipt, Odoo18, "
               "Odoo Apps",
    'description': "Option to select the customised Receipts for each POS. So, "
                   "we can easily updated the Receipt Design for better styles",
    'author': 'ZV',
    'company': 'Cybrosys Techno Solutions',
    'maintainer': 'Cybrosys Techno Solutions',
    'website': 'https://www.cybrosys.com',
    'depends': ['base', 'point_of_sale'],
    'data': [
        'security/ir.model.access.csv',
        'data/pos_receipt_design1_data.xml',
        'data/pos_receipt_design2_data.xml',
        'data/pos_receipt_zad_data.xml',
        'views/pos_receipt_views.xml',
        'views/pos_config_views.xml'
    ],
    'assets': {
        'point_of_sale._assets_pos': [
            'custom_receipts_for_pos/static/src/js/receipt_design.js',
            'custom_receipts_for_pos/static/src/xml/order_receipt.xml',
        ],
    },
    'images': [],
    'license': 'AGPL-3',
    'installable': True,
    'auto_install': False,
    'application': False
}
