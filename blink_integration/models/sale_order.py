from odoo import fields, models
from odoo.tools.float_utils import float_compare
import logging

_logger = logging.getLogger(__name__)

class SaleOrder(models.Model):
    _inherit = 'sale.order'

    sales_channel_id = fields.Many2one(
        'blink.sales.channel',
        string="Sales Channel",
    )
    payment_method = fields.Selection(
        [('Cash','Cash'), ('Bank','Bank'), ('Online','Online'), ('Card','Card')],
        string="Payment Method"
    )
    order_type = fields.Selection(
        [('DELIVERY','Delivery'), ('PICK-UP','Pickup')],
        string="Order Type"
    )
    is_blink_order = fields.Boolean(string="Is Blink Order", default=False, copy=False) #51897 bilal saeed

    blink_order_id = fields.Char(string="Blink Order ID", readonly=True)

    blink_order_status = fields.Selection([
        ('0', 'Pending'),
        ('1', 'Accepted'),
        ('6', 'Ready'),
        ('2', 'Dispatched'),
        ('3', 'Delivered'),
        ('4', 'Rejected')
    ], string="Blink Order Status", default='0', copy=False)

    blink_order_key = fields.Char(string="Blink Order Key", readonly=True, copy=False)

    blink_order_date = fields.Datetime(string="Blink Order Date", copy=False)

    def _set_blink_delivery_move_quantities(self):
        for order in self:
            if not order.is_blink_order:
                continue

            pickings = order.picking_ids.filtered(lambda picking: picking.state not in ('done', 'cancel'))
            for move in pickings.move_ids_without_package.filtered(lambda stock_move: stock_move.state not in ('done', 'cancel')):
                if float_compare(
                    move.quantity,
                    move.product_uom_qty,
                    precision_rounding=move.product_uom.rounding,
                ) != 0:
                    move.quantity = move.product_uom_qty

    def action_confirm(self):
        res = super().action_confirm()
        self._set_blink_delivery_move_quantities()
        return res

    def action_blink_open_cancel_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Cancel Blink Order',
            'res_model': 'blink.cancel.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_order_id': self.id,
            },
        }
