from odoo import models, fields

class AccountMove(models.Model):
    _inherit = 'account.move'
    
    order_type = fields.Selection(
        [('DELIVERY','Delivery'), ('PICK-UP','Pickup')],
        string="Order Type"
    )

    #talha start 36459
    def action_post(self):
        for move in self:
            if move.move_type == 'out_invoice' and move.invoice_origin:
                sale_order = self.env['sale.order'].search([('name', '=', move.invoice_origin)], limit=1)
                if sale_order and sale_order.is_blink_order:
                    # Update the account move date with the business date from the related sale order
                    business_date = sale_order.date_order
                    if business_date:
                        move.invoice_date = business_date
        return super(AccountMove, self).action_post()
    #talha end 36459