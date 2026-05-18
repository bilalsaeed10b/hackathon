from odoo import fields, models, _
from odoo.exceptions import UserError
import logging

_logger = logging.getLogger(__name__)

class BlinkCancelWizard(models.TransientModel):
    _name = 'blink.cancel.wizard'
    _description = 'Blink Cancellation Reason'

    order_id = fields.Many2one(
        'sale.order',
        string='Sale Order',
        required=True,
        help="Blink sale order that will be cancelled in Odoo.",
    )
    remarks = fields.Text(
        string='Reason for Cancellation',
        required=True,
        help="Reason sent back to Blink when cancellation status sync is enabled.",
    )

    def action_confirm_cancel(self):
        self.ensure_one()
        sale_order = self.order_id

        service = self.env['blink.tracker'].sudo()
        if service._get_config_bool('blink_integration.sync_cancel_status', default=True):
            service.action_sync_blink_order_status(sale_order, 4, self.remarks)
        service._return_deliveries(sale_order)
        sale_order.action_cancel()

        return {'type': 'ir.actions.act_window_close'}

    def _return_deliveries(self, sale_order):
        """Backward-compatible wrapper for older actions calling the wizard helper."""
        try:
            return self.env['blink.tracker'].sudo()._return_deliveries(sale_order)
        except Exception:
            _logger.exception("Failed to return Blink delivery")
            raise UserError(_("Delivery return failed. Check the Blink return location setting."))
