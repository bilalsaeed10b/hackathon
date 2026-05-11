from odoo import api, fields, models

class AccountPaymentRegister(models.TransientModel):
    _inherit = 'account.payment.register'
    
    #talha start 36459
    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_ids = self.env.context.get('active_ids', [])
        if active_ids:
            active_model = self.env.context.get('active_model')
            if active_model == 'account.move':
                invoices = self.env['account.move'].browse(active_ids).exists()
            else:
                move_lines = self.env['account.move.line'].browse(active_ids).exists()
                invoices = move_lines.mapped('move_id')

            if invoices and invoices[0].invoice_date:
                res['payment_date'] = invoices[0].invoice_date
        return res
    #talha end 36459
