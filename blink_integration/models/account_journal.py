from odoo import models, fields

class AccountJournal(models.Model):
    _inherit = 'account.journal'
    
    blink_cash_journal = fields.Boolean(
        string="Blink Cash Journal",
        help="Mark this journal as the default Cash journal for Blink orders"
    )
    blink_bank_journal = fields.Boolean(
        string="Blink Bank Journal",
        help="Mark this journal as the default Bank journal for Blink orders"
    )
