from odoo import _, fields, models
from odoo.exceptions import UserError


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    blink_api_url = fields.Char(
        string="Blink API Base URL",
        default="https://api.blinkco.io",
        config_parameter='blink_integration.api_url',
        help="Base URL used for Blink API calls. Change this only if Blink provides a different environment URL.",
    )
    blink_api_username = fields.Char(
        string="Blink API Username",
        config_parameter='blink_integration.api_username',
        help="Blink account username used by Odoo to log in, fetch orders, and send status updates.",
    )
    blink_api_password = fields.Char(
        string="Blink API Password",
        config_parameter='blink_integration.api_password',
        help="Blink account password used with the username above. It is stored as an Odoo system parameter.",
    )
    blink_product_mapping = fields.Selection(
        [
            ('sku', 'SKU / Internal Reference'),
            ('barcode', 'Barcode'),
            ('blink_product_id', 'Blink Product ID'),
        ],
        string="Product Mapping",
        default='sku',
        config_parameter='blink_integration.product_mapping',
        help="Choose how incoming Blink order lines are matched to Odoo products before sale orders are created.",
    )
    blink_delivery_product_id = fields.Many2one(
        'product.product',
        string="Delivery Charges Product",
        config_parameter='blink_integration.delivery_product_id',
        domain="[('sale_ok', '=', True)]",
        help="Service product used for Blink delivery fee lines. If empty and auto-create is enabled, Odoo can create one automatically.",
    )
    blink_discount_product_id = fields.Many2one(
        'product.product',
        string="Discount Product",
        config_parameter='blink_integration.discount_product_id',
        domain="[('sale_ok', '=', True)]",
        help="Service product used for Blink discount lines. If empty and auto-create is enabled, Odoo can create one automatically.",
    )
    blink_return_location_id = fields.Many2one(
        'stock.location',
        string="Cancellation Return Location",
        config_parameter='blink_integration.return_location_id',
        domain="[('usage', '=', 'internal')]",
        help="Internal stock location used when a delivered Blink order is cancelled and products must be returned.",
    )
    blink_sale_order_creation_timing = fields.Selection(
        [
            ('received', 'When order is received'),
            ('accepted', 'When order is accepted'),
        ],
        string="Create Sale Order",
        default='accepted',
        config_parameter='blink_integration.sale_order_creation_timing',
        help="Decides whether Odoo creates the sale order as soon as Blink sends the order, or waits until Blink marks it accepted.",
    )
    blink_auto_confirm_timing = fields.Selection(
        [
            ('manual', 'Manual'),
            ('received', 'When order is received'),
            ('accepted', 'When order is accepted'),
        ],
        string="Confirm Sale Order",
        default='accepted',
        config_parameter='blink_integration.auto_confirm_timing',
        help="Controls when the Blink quotation is confirmed in Odoo. Use Manual if your team wants to review each order first.",
    )
    blink_delivery_validation_timing = fields.Selection(
        [
            ('never', 'Never'),
            ('accepted', 'When accepted'),
            ('dispatched', 'When dispatched'),
            ('delivered', 'When delivered'),
        ],
        string="Validate Delivery",
        default='dispatched',
        config_parameter='blink_integration.delivery_validation_timing',
        help="Blink status that triggers Odoo to validate the delivery order. Set to Never to leave delivery validation manual.",
    )
    blink_invoice_timing = fields.Selection(
        [
            ('never', 'Never'),
            ('accepted', 'When accepted'),
            ('dispatched', 'When dispatched'),
            ('delivered', 'When delivered'),
        ],
        string="Create Invoice",
        default='delivered',
        config_parameter='blink_integration.invoice_timing',
        help="Blink status that triggers customer invoice creation. Set to Never if invoices are created by another workflow.",
    )
    blink_payment_timing = fields.Selection(
        [
            ('never', 'Never'),
            ('with_invoice', 'When invoice is created'),
            ('accepted', 'When accepted'),
            ('dispatched', 'When dispatched'),
            ('delivered', 'When delivered'),
        ],
        string="Register Payment",
        default='delivered',
        config_parameter='blink_integration.payment_timing',
        help="Blink status that triggers payment registration. 'When invoice is created' posts payment immediately after invoice creation.",
    )
    blink_sync_cancel_status = fields.Boolean(
        string="Send Cancellation Status to Blink",
        default=True,
        config_parameter='blink_integration.sync_cancel_status',
        help="When enabled, cancelling a Blink order in Odoo also sends the cancellation status and reason back to Blink.",
    )
    blink_auto_create_service_products = fields.Boolean(
        string="Auto-create Delivery and Discount Products",
        default=True,
        config_parameter='blink_integration.auto_create_service_products',
        help="Automatically creates default service products for delivery charges and discounts when no product is configured.",
    )
    blink_log_retention_days = fields.Integer(
        string="Log Retention Days",
        default=0,
        config_parameter='blink_integration.log_retention_days',
        help="Number of days to keep Blink order logs. Set 0 to keep logs forever.",
    )

    def action_cleanup_blink_logs(self):
        self.ensure_one()
        retention_days = self.blink_log_retention_days or 0
        if retention_days <= 0:
            raise UserError(_("Set Log Retention Days to a value greater than 0 first."))

        cutoff = fields.Datetime.subtract(fields.Datetime.now(), days=retention_days)
        logs = self.env['blink.order.log'].sudo().search([('date', '<', cutoff)])
        count = len(logs)
        logs.unlink()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Blink Logs'),
                'message': _('%s old Blink log(s) removed.') % count,
                'type': 'success',
                'sticky': False,
            },
        }
