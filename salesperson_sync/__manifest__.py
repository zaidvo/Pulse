{
    'name': 'Salesperson Sync',
    'summary': 'Send eligible salespeople from Central to tills, and the chosen salesperson back with each sale.',
    'version': '18.0.1.0.0',
    'category': 'Sales/Point of Sale',
    'license': 'LGPL-3',
    'depends': ['central_to_till', 'salesperson_commission'],
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'auto_install': True,
}
