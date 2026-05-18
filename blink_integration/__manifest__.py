{
    'name': 'Blink Integration',
    'version': '2.0',
    'author': 'Bilal Saeed | Odolution',
    'category': '',
    'summary': 'Generic integration with Blink',
    'description': """""",
    'depends': ['sale_stock', 'account'],
    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron.xml',
        'views/blink_cancel_wizard.xml',
        'views/blink_refetch_wizard.xml',
        'views/blink_tracker_view.xml',
        'views/blink_menu.xml',
        'views/sale_order.xml',
        'views/res_config_settings.xml',
        'views/account_journal.xml',
        'views/account_payment.xml',
        'views/product_product.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'blink_integration/static/src/css/blink_backend.css',
            'blink_integration/static/src/js/blink_backend.js',
        ],
    },

    
    'installable': True,
    'license': 'LGPL-3',
    'application': True,
    'sequence': -10000
}
