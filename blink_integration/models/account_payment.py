from odoo import models, fields

class AccountPayment(models.Model):
    _inherit = 'account.payment'

    sales_channel_id = fields.Many2one(
        'blink.sales.channel',
        string="Sales Channel",
        readonly=True,
    )
