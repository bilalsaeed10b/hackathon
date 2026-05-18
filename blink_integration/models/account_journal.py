from odoo import models, fields

class AccountJournal(models.Model):
    _inherit = 'account.journal'
    
    blink_cash_journal = fields.Boolean(
        string="Blink Cash Journal",
        help="Use this journal when Blink sends a Cash payment method."
    )
    blink_bank_journal = fields.Boolean(
        string="Blink Bank Journal",
        help="Use this journal when Blink sends a Bank, Online, or Card payment method."
    )
