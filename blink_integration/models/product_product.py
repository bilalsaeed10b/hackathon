from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    blink_product_id = fields.Char(
        string="Blink Product ID",
        copy=False,
        index=True,
        help="External product identifier from Blink. Used when Blink product mapping is set to Blink Product ID.",
    )


class ProductProduct(models.Model):
    _inherit = 'product.product'

    blink_product_id = fields.Char(
        related='product_tmpl_id.blink_product_id',
        readonly=False,
        store=True,
        index=True,
    )
