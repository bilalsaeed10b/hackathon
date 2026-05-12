{
    'name': 'AI Test Assistant',
    'version': '1.0',
    'author': 'Odolution',
    'category': 'Productivity',
    'summary': 'Floating assistant for safe Odoo scenario testing',
    'description': """
AI Test Assistant adds a floating backend widget and a safe, allowlisted
scenario runner for creating and verifying test records.
""",
    'depends': ['web', 'mrp', 'stock', 'sale_management'],
    'data': [
        'security/ir.model.access.csv',
        'views/res_config_settings_views.xml',
        'views/ai_test_assistant_run_views.xml',
        'views/ai_test_assistant_menu.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'ai_test_assistant/static/src/js/assistant_widget.js',
            'ai_test_assistant/static/src/xml/assistant_widget.xml',
            'ai_test_assistant/static/src/scss/assistant_widget.scss',
        ],
    },
    'installable': True,
    'application': True,
    'license': 'LGPL-3',
}
