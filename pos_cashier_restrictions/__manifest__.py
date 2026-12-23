{
    'name': 'POS Cashier UI',
    'summary': 'Simplify till controls and add a remove button to each cart line',
    'version': '18.0.1.1.0',
    'license': 'LGPL-3',
    'depends': ['point_of_sale'],
    'assets': {
        'point_of_sale._assets_pos': [
            'pos_cashier_restrictions/static/src/order_summary.js',
            'pos_cashier_restrictions/static/src/xml/control_buttons.xml',
        ],
    },
    'installable': True,
}
