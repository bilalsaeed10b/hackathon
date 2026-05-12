import re

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


THEME_KEY_RE = re.compile(r'^[a-z0-9_]+$')


class BackendTheme(models.Model):
    _name = 'backend.theme'
    _description = 'Backend Theme'
    _order = 'sequence, name'

    name = fields.Char(required=True, translate=True)
    key = fields.Char(required=True, index=True)
    css_class = fields.Char(compute='_compute_css_class', store=True)
    description = fields.Text(translate=True)
    active = fields.Boolean(default=True)
    sequence = fields.Integer(default=10)
    category = fields.Selection(
        [
            ('default', 'Default'),
            ('glass', 'Glass'),
            ('dark', 'Dark'),
            ('light', 'Light'),
            ('accessibility', 'Accessibility'),
        ],
        default='light',
        required=True,
    )
    is_dark = fields.Boolean()
    is_builtin = fields.Boolean(default=False, readonly=True)
    allowed_group_ids = fields.Many2many(
        'res.groups',
        'backend_theme_res_groups_rel',
        'theme_id',
        'group_id',
        string='Allowed Groups',
        help='Leave empty to allow every internal user to select this theme.',
    )
    preview_color_1 = fields.Char(default='#ffffff')
    preview_color_2 = fields.Char(default='#714b67')
    preview_color_3 = fields.Char(default='#017e84')

    _key_uniq = models.Constraint('unique(key)', 'Theme keys must be unique.')

    @api.depends('key')
    def _compute_css_class(self):
        for theme in self:
            theme.css_class = theme.key and f'bt-theme-{theme.key}' or False

    @api.constrains('key')
    def _check_key(self):
        for theme in self:
            if theme.key and not THEME_KEY_RE.match(theme.key):
                raise ValidationError(
                    'Theme keys may only contain lowercase letters, numbers, and underscores.'
                )

    def _is_available_for_user(self, user):
        self.ensure_one()
        if not self.active:
            return False
        return not self.allowed_group_ids or bool(self.allowed_group_ids & user.group_ids)

    def write(self, vals):
        if 'key' in vals:
            for theme in self:
                if theme.is_builtin and vals['key'] != theme.key:
                    raise UserError('Built-in theme technical keys cannot be changed.')
        return super().write(vals)

    def unlink(self):
        if any(theme.is_builtin for theme in self) and not self.env.user.has_group('base.group_system'):
            raise UserError('Only administrators can delete built-in backend themes.')
        return super().unlink()
