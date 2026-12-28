{
    'name': 'POS Salesperson Commission',
    'version': '18.0.1.0.0',
    'category': 'Point of Sale',
    'summary': 'Assign an eligible employee as salesperson on POS orders',
    'license': 'LGPL-3',
    'depends': ['point_of_sale', 'hr', 'pos_hr'],
    'data': [
        'views/hr_employee_views.xml',
        'views/pos_order_views.xml',
    ],
    'assets': {
        'point_of_sale._assets_pos': [
            'salesperson_commission/static/src/js/pos_store.js',
            'salesperson_commission/static/src/xml/control_buttons.xml',
        ],
    },
    'installable': True,
    'application': False,
}
