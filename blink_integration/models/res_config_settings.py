from odoo import _, fields, models
from odoo.exceptions import UserError


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    blink_api_url = fields.Char(
        string="Blink API Base URL",
        default="https://api.blinkco.io",
        config_parameter='blink_integration.api_url',
    )
    blink_api_username = fields.Char(
        string="Blink API Username",
        config_parameter='blink_integration.api_username',
    )
    blink_api_password = fields.Char(
        string="Blink API Password",
        config_parameter='blink_integration.api_password',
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
        help="Choose how Blink products are matched with Odoo products.",
    )
    blink_delivery_product_id = fields.Many2one(
        'product.product',
        string="Delivery Charges Product",
        config_parameter='blink_integration.delivery_product_id',
        domain="[('sale_ok', '=', True)]",
    )
    blink_discount_product_id = fields.Many2one(
        'product.product',
        string="Discount Product",
        config_parameter='blink_integration.discount_product_id',
        domain="[('sale_ok', '=', True)]",
    )
    blink_return_location_id = fields.Many2one(
        'stock.location',
        string="Cancellation Return Location",
        config_parameter='blink_integration.return_location_id',
        domain="[('usage', '=', 'internal')]",
    )
    blink_sale_order_creation_timing = fields.Selection(
        [
            ('received', 'When order is received'),
            ('accepted', 'When order is accepted'),
        ],
        string="Create Sale Order",
        default='accepted',
        config_parameter='blink_integration.sale_order_creation_timing',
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
    )
    blink_sync_cancel_status = fields.Boolean(
        string="Send Cancellation Status to Blink",
        default=True,
        config_parameter='blink_integration.sync_cancel_status',
    )
    blink_auto_create_service_products = fields.Boolean(
        string="Auto-create Delivery and Discount Products",
        default=True,
        config_parameter='blink_integration.auto_create_service_products',
    )
    blink_log_retention_days = fields.Integer(
        string="Log Retention Days",
        default=0,
        config_parameter='blink_integration.log_retention_days',
        help="Set 0 to keep logs forever.",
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
