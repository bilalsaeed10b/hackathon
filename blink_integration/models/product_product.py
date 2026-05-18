from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    blink_product_id = fields.Char(
        string="Blink Product ID",
        copy=False,
        index=True,
        help="Blink POS Mapping ID for this product. Use this when Blink settings map POS Mapping ID to the custom Blink Product ID field.",
    )


class ProductProduct(models.Model):
    _inherit = 'product.product'

    blink_product_id = fields.Char(
        related='product_tmpl_id.blink_product_id',
        readonly=False,
        store=True,
        index=True,
    )
