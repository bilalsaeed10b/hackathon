{
    'name': 'Backend Theme Manager',
    'version': '1.0',
    'author': 'Odolution',
    'category': 'Productivity',
    'summary': 'Polished backend themes for Odoo',
    'description': """
Backend theme engine with company defaults, per-user switching, and themed
backend surfaces for forms, lists, kanban views, dialogs, chatter, and x2many
fields.
""",
    'depends': ['web', 'base_setup'],
    'data': [
        'security/backend_theme_groups.xml',
        'security/ir.model.access.csv',
        'security/backend_theme_rules.xml',
        'data/backend_theme_data.xml',
        'views/backend_theme_control_views.xml',
        'views/backend_theme_views.xml',
        'views/res_config_settings_views.xml',
        'views/res_users_views.xml',
        'views/menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'backend_theme_manager/static/src/js/theme_service.js',
            'backend_theme_manager/static/src/js/theme_switcher.js',
            'backend_theme_manager/static/src/xml/theme_switcher.xml',
            'backend_theme_manager/static/src/scss/themes/default.scss',
            'backend_theme_manager/static/src/scss/themes/glass_wallet.scss',
            'backend_theme_manager/static/src/scss/themes/midnight_focus.scss',
            'backend_theme_manager/static/src/scss/themes/executive_graphite.scss',
            'backend_theme_manager/static/src/scss/themes/soft_aurora.scss',
            'backend_theme_manager/static/src/scss/themes/high_contrast.scss',
            'backend_theme_manager/static/src/scss/components/shell.scss',
            'backend_theme_manager/static/src/scss/components/forms.scss',
            'backend_theme_manager/static/src/scss/components/lists.scss',
            'backend_theme_manager/static/src/scss/components/x2many.scss',
            'backend_theme_manager/static/src/scss/components/kanban.scss',
            'backend_theme_manager/static/src/scss/components/dialogs.scss',
            'backend_theme_manager/static/src/scss/components/chatter.scss',
            'backend_theme_manager/static/src/scss/components/controls.scss',
            'backend_theme_manager/static/src/scss/backend_theme.scss',
        ],
    },
    'installable': True,
    'application': True,
    'license': 'LGPL-3',
}
