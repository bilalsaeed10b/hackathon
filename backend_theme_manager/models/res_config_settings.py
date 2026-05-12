from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    backend_theme_id = fields.Many2one(
        related='company_id.backend_theme_id',
        readonly=False,
        string='Default Backend Theme',
    )
    backend_theme_allow_user_switching = fields.Boolean(
        related='company_id.backend_theme_allow_user_switching',
        readonly=False,
        string='Allow User Theme Switching',
    )
    backend_theme_glass_effects = fields.Boolean(
        related='company_id.backend_theme_glass_effects',
        readonly=False,
        string='Enable Glass Effects',
    )
    backend_theme_decorative_backgrounds = fields.Boolean(
        related='company_id.backend_theme_decorative_backgrounds',
        readonly=False,
        string='Enable Decorative Backgrounds',
    )
    backend_theme_background_style = fields.Selection(
        related='company_id.backend_theme_background_style',
        readonly=False,
        string='Background Style',
    )
    backend_theme_compact_x2many = fields.Boolean(
        related='company_id.backend_theme_compact_x2many',
        readonly=False,
        string='Compact One2many Styling',
    )
    backend_theme_reduced_transparency = fields.Boolean(
        related='company_id.backend_theme_reduced_transparency',
        readonly=False,
        string='Reduced Transparency',
    )
