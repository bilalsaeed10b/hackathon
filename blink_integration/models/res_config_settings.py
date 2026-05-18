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
            ('sku', 'Blink SKU to Odoo Internal Reference'),
            ('barcode', 'Blink SKU to Odoo Barcode'),
            ('blink_product_id', 'Blink POS Mapping ID'),
            ('sku_then_pos', 'Try SKU first, then POS Mapping ID'),
            ('pos_then_sku', 'Try POS Mapping ID first, then SKU'),
        ],
        string="Product Mapping",
        default='sku',
        config_parameter='blink_integration.product_mapping',
        help="Choose which Blink identifier is used to match incoming order lines to Odoo products.",
    )
    blink_pos_mapping_target_field = fields.Selection(
        [
            ('blink_product_id', 'Blink Product ID field'),
            ('default_code', 'Internal Reference'),
            ('barcode', 'Barcode'),
        ],
        string="POS Mapping ID Target",
        default='blink_product_id',
        config_parameter='blink_integration.pos_mapping_target_field',
        help="Odoo product field searched when the selected strategy uses Blink POS Mapping ID.",
    )
    blink_product_duplicate_policy = fields.Selection(
        [
            ('newest', 'Use newest matching product'),
            ('oldest', 'Use oldest matching product'),
            ('error', 'Stop and show an error'),
        ],
        string="Duplicate Product Matches",
        default='newest',
        config_parameter='blink_integration.product_duplicate_policy',
        help="Controls what happens if more than one Odoo product has the same selected SKU, barcode, or POS mapping value.",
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
    blink_refetch_existing_order_action = fields.Selection(
        [
            ('skip', 'Skip existing sale orders'),
            ('log_status', 'Refresh log and status only'),
            ('documents', 'Refresh log, status, and documents'),
        ],
        string="Existing Order Re-fetch",
        default='log_status',
        config_parameter='blink_integration.refetch_existing_order_action',
        help="Controls what re-fetch does when the Blink sale order already exists. It never rewrites existing order lines.",
    )
    blink_refetch_create_missing_orders = fields.Boolean(
        string="Create Missing Orders",
        default=True,
        config_parameter='blink_integration.refetch_create_missing_orders',
        help="When enabled, re-fetch creates missing sale orders if settings allow creation at the current Blink status.",
    )
    blink_refetch_skip_terminal_logs = fields.Boolean(
        string="Skip Completed Logs",
        default=True,
        config_parameter='blink_integration.refetch_skip_terminal_logs',
        help="Skips successful, delivered, dispatched, and cancelled logs during catch-up unless the order is explicitly requested.",
    )
    blink_refetch_page_limit = fields.Integer(
        string="Order List Page Limit",
        default=5,
        config_parameter='blink_integration.refetch_page_limit',
        help="Maximum pages read from Blink getOrderList for today/date-range sync. Keeps catch-up runs controlled.",
    )
    blink_refetch_max_orders = fields.Integer(
        string="Maximum Orders per Run",
        default=100,
        config_parameter='blink_integration.refetch_max_orders',
        help="Maximum Blink orders processed in one manual or scheduled catch-up run.",
    )
    blink_auto_catchup_enabled = fields.Boolean(
        string="Scheduled Catch-up",
        default=False,
        config_parameter='blink_integration.auto_catchup_enabled',
        help="Runs a scheduled Blink catch-up job to look for missed orders without a user starting the wizard.",
    )
    blink_auto_catchup_lookback_hours = fields.Integer(
        string="Catch-up Lookback Hours",
        default=24,
        config_parameter='blink_integration.auto_catchup_lookback_hours',
        help="Scheduled catch-up scans Blink orders from this many hours back.",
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
            if settings.blink_refetch_page_limit <= 0:
                errors.append(_("Order List Page Limit must be greater than 0."))
            if settings.blink_refetch_max_orders <= 0:
                errors.append(_("Maximum Orders per Run must be greater than 0."))
            if settings.blink_auto_catchup_lookback_hours <= 0:
                errors.append(_("Catch-up Lookback Hours must be greater than 0."))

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
        result = super().set_values()
        cron = self.env.ref('blink_integration.ir_cron_blink_auto_catchup', raise_if_not_found=False)
        if cron:
            for settings in self:
                cron.sudo().write({'active': bool(settings.blink_auto_catchup_enabled)})
        return result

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
