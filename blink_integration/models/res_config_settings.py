from odoo import _, fields, models
from odoo.exceptions import UserError, ValidationError


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    _BLINK_STAGE_SEQUENCE = {
        'received': 1,
        'accepted': 2,
        'dispatched': 3,
        'delivered': 4,
    }
    _BLINK_STAGE_LABELS = {
        'received': "When order is received",
        'accepted': "When order is accepted",
        'dispatched': "When dispatched",
        'delivered': "When delivered",
        'manual': "Manual",
        'never': "Never",
        'with_invoice': "When invoice is created",
    }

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

    def _blink_stage_label(self, value):
        return _(self._BLINK_STAGE_LABELS.get(value, value or "Not set"))

    def _blink_stage_is_before(self, value, minimum):
        return self._BLINK_STAGE_SEQUENCE.get(value, 0) < self._BLINK_STAGE_SEQUENCE.get(minimum, 0)

    def _validate_blink_automation_settings(self):
        for settings in self:
            errors = []
            creation_timing = settings.blink_sale_order_creation_timing or 'accepted'
            confirm_timing = settings.blink_auto_confirm_timing or 'manual'
            delivery_timing = settings.blink_delivery_validation_timing or 'never'
            invoice_timing = settings.blink_invoice_timing or 'never'
            payment_timing = settings.blink_payment_timing or 'never'

            if settings.blink_log_retention_days < 0:
                errors.append(_("Log Retention Days cannot be negative. Use 0 to keep logs forever."))

            if confirm_timing != 'manual' and settings._blink_stage_is_before(confirm_timing, creation_timing):
                errors.append(_(
                    "Confirm Sale Order cannot be set to '%(confirm)s' when Create Sale Order is '%(create)s'. "
                    "The sale order does not exist yet at that stage."
                ) % {
                    'confirm': settings._blink_stage_label(confirm_timing),
                    'create': settings._blink_stage_label(creation_timing),
                })

            if confirm_timing == 'manual':
                automatic_fields = [
                    (delivery_timing, 'never', _("Validate Delivery")),
                    (invoice_timing, 'never', _("Create Invoice")),
                    (payment_timing, 'never', _("Register Payment")),
                ]
                for timing, allowed_value, label in automatic_fields:
                    if timing != allowed_value:
                        errors.append(_(
                            "%(field)s must be 'Never' when Confirm Sale Order is 'Manual'. "
                            "Odoo cannot safely automate documents for a quotation that may never be confirmed."
                        ) % {'field': label})
            else:
                for timing, label in [
                    (delivery_timing, _("Validate Delivery")),
                    (invoice_timing, _("Create Invoice")),
                ]:
                    if timing != 'never' and settings._blink_stage_is_before(timing, confirm_timing):
                        errors.append(_(
                            "%(field)s cannot be set to '%(timing)s' because Confirm Sale Order is '%(confirm)s'. "
                            "Documents can only be automated after the sale order is confirmed."
                        ) % {
                            'field': label,
                            'timing': settings._blink_stage_label(timing),
                            'confirm': settings._blink_stage_label(confirm_timing),
                        })

                if payment_timing == 'with_invoice':
                    if invoice_timing == 'never':
                        errors.append(_(
                            "Register Payment cannot be 'When invoice is created' while Create Invoice is 'Never'."
                        ))
                elif payment_timing != 'never':
                    if settings._blink_stage_is_before(payment_timing, confirm_timing):
                        errors.append(_(
                            "Register Payment cannot be set to '%(payment)s' because Confirm Sale Order is '%(confirm)s'. "
                            "Payment registration requires a confirmed sale order."
                        ) % {
                            'payment': settings._blink_stage_label(payment_timing),
                            'confirm': settings._blink_stage_label(confirm_timing),
                        })
                    if invoice_timing == 'never':
                        errors.append(_(
                            "Register Payment cannot be set to '%(payment)s' while Create Invoice is 'Never'. "
                            "A payment needs an invoice to reconcile against."
                        ) % {'payment': settings._blink_stage_label(payment_timing)})
                    elif settings._blink_stage_is_before(payment_timing, invoice_timing):
                        errors.append(_(
                            "Register Payment cannot be set to '%(payment)s' when Create Invoice is '%(invoice)s'. "
                            "The invoice does not exist yet at the payment stage."
                        ) % {
                            'payment': settings._blink_stage_label(payment_timing),
                            'invoice': settings._blink_stage_label(invoice_timing),
                        })

            if errors:
                raise ValidationError(_("Please fix the Blink automation settings:\n\n%s") % "\n".join(
                    "- %s" % error for error in errors
                ))

    def set_values(self):
        self._validate_blink_automation_settings()
        return super().set_values()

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
