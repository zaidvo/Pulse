{
    'name': 'POS Cashier UI',
    'summary': 'Simplify till controls, hide price changes, payment edits and email receipts, '
               'remove cart lines, '
               'and record an optional customer name and phone on each order',
    'version': '18.0.3.0.0',
    'license': 'LGPL-3',
    'depends': ['point_of_sale'],
    'data': [
        'views/pos_order_views.xml',
    ],
    'assets': {
        'point_of_sale._assets_pos': [
            'pos_cashier_restrictions/static/src/order_summary.js',
            'pos_cashier_restrictions/static/src/numpad.scss',
            'pos_cashier_restrictions/static/src/customer_info.js',
            'pos_cashier_restrictions/static/src/xml/control_buttons.xml',
            'pos_cashier_restrictions/static/src/xml/customer_info.xml',
        ],
    },
    'installable': True,
}
