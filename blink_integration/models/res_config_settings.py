from odoo import fields, models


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
