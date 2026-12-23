{
    'name': 'POS Cashier Restrictions',
    'summary': 'Hide Actions and Customer buttons on tills for all logins',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['point_of_sale'],
    'assets': {
        'point_of_sale._assets_pos': [
            'pos_cashier_restrictions/static/src/xml/control_buttons.xml',
        ],
    },
    'installable': True,
}
