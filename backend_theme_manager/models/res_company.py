from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    backend_theme_id = fields.Many2one(
        'backend.theme',
        string='Default Backend Theme',
        domain=[('active', '=', True)],
        ondelete='set null',
    )
    backend_theme_allow_user_switching = fields.Boolean(
        string='Allow User Theme Switching',
        default=True,
    )
    backend_theme_glass_effects = fields.Boolean(
        string='Enable Glass Effects',
        default=True,
    )
    backend_theme_decorative_backgrounds = fields.Boolean(
        string='Enable Decorative Backgrounds',
        default=False,
    )
    backend_theme_background_style = fields.Selection(
        [
            ('theme_default', 'Theme Default'),
            ('solid', 'Solid'),
            ('soft_gradient', 'Soft Gradient'),
            ('mesh_glow', 'Mesh Glow'),
            ('subtle_grid', 'Subtle Grid'),
        ],
        string='Background Style',
        default='theme_default',
        required=True,
    )
    backend_theme_compact_x2many = fields.Boolean(
        string='Compact One2many Styling',
        default=True,
    )
    backend_theme_reduced_transparency = fields.Boolean(
        string='Reduced Transparency',
        default=False,
    )
