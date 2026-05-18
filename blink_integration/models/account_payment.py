from odoo import models, fields

class AccountPayment(models.Model):
    _inherit = 'account.payment'

    sales_channel_id = fields.Many2one(
        'blink.sales.channel',
        string="Sales Channel",
        readonly=True,
        help="Blink sales channel copied from the originating order for payment reporting.",
    )
