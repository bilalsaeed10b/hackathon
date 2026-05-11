from odoo import models, fields, api

class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def button_validate(self):
        res = super(StockPicking, self).button_validate()
        for picking in self:
            if picking.sale_id.is_blink_order and picking.sale_id.blink_order_id:
                #update date done with business_date from pos session
                #search for active pos session of current company and then fetch business date from it
                pos_session = self.env['pos.session'].search([('company_id', '=', picking.company_id.id), ('state', '=', 'opened')], limit=1)
                if pos_session and pos_session.business_date:
                    business_date = pos_session.business_date

                    picking.date_done = business_date
                    moves = picking.move_ids_without_package
                    moves.write({'date': business_date})
                    moves.move_line_ids.write({'date': business_date})

                    layer_ids = moves.stock_valuation_layer_ids.ids
                    if layer_ids:
                        self.env.cr.execute(
                            "UPDATE stock_valuation_layer SET create_date = %s WHERE id = ANY(%s)",
                            (business_date, layer_ids))
                    
                    account_move_ids = moves.stock_valuation_layer_ids.account_move_id.ids
                    if account_move_ids:
                        self.env.cr.execute(
                            "UPDATE account_move SET date = %s WHERE id = ANY(%s)",
                            (business_date, account_move_ids)
                        )
                        # Also update the move lines (journal items) date
                        self.env.cr.execute(
                            "UPDATE account_move_line SET date = %s WHERE move_id = ANY(%s)",
                            (business_date, account_move_ids)
                        )

        return res