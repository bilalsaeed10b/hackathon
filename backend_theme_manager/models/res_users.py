from odoo import api, fields, models
from odoo.exceptions import UserError


class ResUsers(models.Model):
    _inherit = 'res.users'

    backend_theme_id = fields.Many2one(
        'backend.theme',
        string='Backend Theme',
        domain=[('active', '=', True)],
        ondelete='set null',
    )
    backend_theme_mode = fields.Selection(
        [
            ('company_default', 'Use Company Default'),
            ('custom', 'Custom Theme'),
        ],
        string='Backend Theme Mode',
        default='company_default',
        required=True,
    )

    @property
    def SELF_READABLE_FIELDS(self):
        return super().SELF_READABLE_FIELDS + ['backend_theme_id', 'backend_theme_mode']

    @property
    def SELF_WRITEABLE_FIELDS(self):
        return super().SELF_WRITEABLE_FIELDS + ['backend_theme_id', 'backend_theme_mode']

    def _get_default_backend_theme(self):
        theme = self.env.ref('backend_theme_manager.theme_odoo_default', raise_if_not_found=False)
        if theme and theme.active:
            return theme
        return self.env['backend.theme'].sudo().search([('key', '=', 'odoo_default')], limit=1)

    def _get_available_backend_themes(self):
        self.ensure_one()
        themes = self.env['backend.theme'].sudo().search([('active', '=', True)])
        return themes.filtered(lambda theme: theme._is_available_for_user(self))

    def _get_effective_backend_theme(self):
        self.ensure_one()
        company = self.company_id
        available_themes = self._get_available_backend_themes()
        default_theme = self._get_default_backend_theme()

        if (
            company.backend_theme_allow_user_switching
            and self.backend_theme_mode == 'custom'
            and self.backend_theme_id in available_themes
        ):
            return self.backend_theme_id

        if company.backend_theme_id in available_themes:
            return company.backend_theme_id

        if default_theme:
            return default_theme

        return available_themes[:1]

    def _backend_theme_to_client_dict(self, theme):
        return {
            'id': theme.id,
            'name': theme.name,
            'key': theme.key,
            'cssClass': theme.css_class,
            'description': theme.description or '',
            'category': theme.category,
            'isDark': theme.is_dark,
            'previewColors': [
                theme.preview_color_1,
                theme.preview_color_2,
                theme.preview_color_3,
            ],
        }

    def _get_backend_theme_color_scheme(self, theme):
        if not theme or theme.key == 'odoo_default':
            return False
        return 'dark' if theme.is_dark else 'light'

    def _get_backend_theme_client_payload(self):
        self.ensure_one()
        company = self.company_id
        available_themes = self._get_available_backend_themes()
        effective_theme = self._get_effective_backend_theme()
        default_theme = self._get_default_backend_theme()

        return {
            'allowUserSwitching': bool(company.backend_theme_allow_user_switching),
            'mode': self.backend_theme_mode,
            'currentThemeKey': effective_theme.key if effective_theme else 'odoo_default',
            'userThemeKey': self.backend_theme_id.key if self.backend_theme_id else False,
            'companyThemeKey': company.backend_theme_id.key if company.backend_theme_id else False,
            'defaultThemeKey': default_theme.key if default_theme else 'odoo_default',
            'colorScheme': self._get_backend_theme_color_scheme(effective_theme),
            'settings': {
                'glassEffects': bool(company.backend_theme_glass_effects),
                'decorativeBackgrounds': bool(company.backend_theme_decorative_backgrounds),
                'backgroundStyle': company.backend_theme_background_style or 'theme_default',
                'compactX2many': bool(company.backend_theme_compact_x2many),
                'reducedTransparency': bool(company.backend_theme_reduced_transparency),
            },
            'themes': [
                self._backend_theme_to_client_dict(theme)
                for theme in available_themes.sorted(lambda theme: (theme.sequence, theme.name or ''))
            ],
        }

    @api.model
    def get_backend_theme_payload(self):
        return self.env.user._get_backend_theme_client_payload()

    @api.model
    def set_backend_theme(self, theme_key=False, use_company_default=False):
        user = self.env.user
        if not user.company_id.backend_theme_allow_user_switching:
            raise UserError('User theme switching is disabled by the administrator.')

        if use_company_default or not theme_key:
            user.sudo().write({
                'backend_theme_mode': 'company_default',
                'backend_theme_id': False,
            })
            return user._get_backend_theme_client_payload()

        available_themes = user._get_available_backend_themes()
        theme = available_themes.filtered(lambda item: item.key == theme_key)[:1]
        if not theme:
            raise UserError('This theme is not available for your user.')

        user.sudo().write({
            'backend_theme_mode': 'custom',
            'backend_theme_id': theme.id,
        })
        return user._get_backend_theme_client_payload()
