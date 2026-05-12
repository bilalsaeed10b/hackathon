from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestBackendThemeManager(TransactionCase):

    def setUp(self):
        super().setUp()
        self.Theme = self.env['backend.theme']
        self.user = self.env.user
        self.company = self.user.company_id
        self.default_theme = self.env.ref('backend_theme_manager.theme_odoo_default')
        self.glass_theme = self.env.ref('backend_theme_manager.theme_glass_wallet')
        self.dark_theme = self.env.ref('backend_theme_manager.theme_midnight_focus')

    def test_theme_key_validation(self):
        with self.assertRaises(ValidationError):
            self.Theme.create({
                'name': 'Invalid Theme',
                'key': 'Invalid-Key',
            })

    def test_effective_theme_precedence(self):
        self.company.backend_theme_allow_user_switching = True
        self.company.backend_theme_id = self.glass_theme
        self.user.backend_theme_mode = 'company_default'
        self.user.backend_theme_id = False

        self.assertEqual(self.user._get_effective_backend_theme(), self.glass_theme)

        self.user.backend_theme_mode = 'custom'
        self.user.backend_theme_id = self.dark_theme
        self.assertEqual(self.user._get_effective_backend_theme(), self.dark_theme)

        self.company.backend_theme_allow_user_switching = False
        self.assertEqual(self.user._get_effective_backend_theme(), self.glass_theme)

    def test_inactive_theme_falls_back_to_default(self):
        self.company.backend_theme_allow_user_switching = True
        self.company.backend_theme_id = False
        self.user.backend_theme_mode = 'custom'
        self.user.backend_theme_id = self.glass_theme

        self.glass_theme.active = False

        self.assertEqual(self.user._get_effective_backend_theme(), self.default_theme)

    def test_group_restricted_theme_visibility(self):
        group = self.env['res.groups'].create({'name': 'Theme Test Group'})
        self.glass_theme.allowed_group_ids = [(6, 0, group.ids)]

        available = self.user._get_available_backend_themes()

        self.assertNotIn(self.glass_theme, available)

    def test_user_can_save_available_theme(self):
        self.company.backend_theme_allow_user_switching = True

        payload = self.env['res.users'].set_backend_theme(self.glass_theme.key)

        self.assertEqual(payload['currentThemeKey'], self.glass_theme.key)
        self.assertEqual(payload['colorScheme'], 'dark')
        self.assertEqual(self.user.backend_theme_mode, 'custom')
        self.assertEqual(self.user.backend_theme_id, self.glass_theme)

    def test_default_theme_does_not_override_odoo_color_scheme(self):
        self.company.backend_theme_allow_user_switching = True
        self.company.backend_theme_id = self.default_theme
        self.user.backend_theme_mode = 'company_default'
        self.user.backend_theme_id = False

        payload = self.user._get_backend_theme_client_payload()

        self.assertFalse(payload['colorScheme'])

    def test_user_switching_disabled_blocks_save(self):
        self.company.backend_theme_allow_user_switching = False

        with self.assertRaises(UserError):
            self.env['res.users'].set_backend_theme(self.glass_theme.key)
