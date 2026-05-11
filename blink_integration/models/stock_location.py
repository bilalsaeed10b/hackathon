from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError


class StockLocation(models.Model):
    _inherit = 'stock.location'

    is_raw_waste = fields.Boolean(
        string='Raw Waste Location',
        copy=False,
        index=True,
        help='Use this location as the Blink cancellation return destination.',
    )

    @api.constrains('is_raw_waste')
    def _check_single_raw_waste_location(self):
        for location in self.filtered('is_raw_waste'):
            raw_waste_count = self.sudo().with_context(active_test=False).search_count([
                ('is_raw_waste', '=', True),
                ('company_id', '=', location.company_id.id),
            ])
            if raw_waste_count > 1:
                raise ValidationError(
                    _('Only one stock location can be marked as Raw Waste Location for %s.')
                    % (location.company_id.display_name or _('Shared Locations'))
                )

    @api.model
    def _get_raw_waste_location(self, company):
        raw_waste_locations = self.sudo().with_context(active_test=False).search([
            ('is_raw_waste', '=', True),
            ('company_id', '=', company.id),
        ], limit=2)
        if not raw_waste_locations:
            raise UserError(_('Please configure one Raw Waste Location for %s.') % company.display_name)
        if len(raw_waste_locations) > 1:
            raise UserError(_('Only one stock location can be marked as Raw Waste Location for %s.') % company.display_name)
        return raw_waste_locations
