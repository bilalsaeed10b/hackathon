from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    blink_product_id = fields.Char(
        string="Blink Product ID",
        copy=False,
        index=True,
        help="Optional legacy Blink product identifier kept for older mappings and troubleshooting.",
    )


class ProductProduct(models.Model):
    _inherit = 'product.product'

    blink_product_id = fields.Char(
        related='product_tmpl_id.blink_product_id',
        readonly=False,
        store=True,
        index=True,
    )
