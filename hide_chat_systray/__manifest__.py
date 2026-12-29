{
    'name': 'Hide Top Bar Chat Icon',
    'version': '18.0.1.0.0',
    'category': 'Hidden',
    'summary': 'Hides the messaging chat bubble icon from the top systray bar for all users',
    'license': 'LGPL-3',
    'depends': ['web', 'mail'],
    'assets': {
        'web.assets_backend': [
            'hide_chat_systray/static/src/js/hide_chat_systray.js',
        ],
    },
    'installable': True,
    'application': False,
}
