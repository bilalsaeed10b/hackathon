from odoo import http, fields
from odoo.http import request 
from datetime import timedelta
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare
import json
import logging

from odoo.addons.blink_integration.models.blink_process_logging import (
    bind_blink_order_log,
    blink_order_log_capture,
)

_logger = logging.getLogger(__name__)

class BlinkStatusWebhookController(http.Controller):

    # Legacy project-specific route disabled. Generic /blink-status route is defined below.
    # @http.route('/blink-status', type='jsonrpc', auth='public', csrf=False, methods=['POST'])
    def blink_status_update(self, **kwargs):
        """Receive Blink order status update and process order accordingly"""
        with blink_order_log_capture(request.env):
            return self._blink_status_update_with_persistent_logs(**kwargs)

    def _blink_status_update_with_persistent_logs(self, **kwargs):
        _logger.info("🔔 ========== BLINK STATUS WEBHOOK STARTED ==========")
        
        try:
            _logger.info("📥 Step 1: Parsing status payload")
            raw_data = request.httprequest.data.decode('utf-8')
            _logger.info(f"📄 Raw JSON payload: {raw_data}") 

            data = json.loads(raw_data)
            if not data:
                _logger.warning("⚠️ Empty JSON payload received")
                return {"status": "error", "message": "No JSON payload received"}

            blink_order_id = data.get('blink_order_id')
            status = data.get('status')  # 0=received, 1=accepted, 2=dispatched, etc.
            branch_id = data.get('blink_branch_id')
            
            _logger.info(f"📦 Blink Status Update - Order ID: {blink_order_id}, Status: {status}, Branch: {branch_id}")

            if not blink_order_id or status is None:
                _logger.warning("⚠️ Missing blink_order_id or status in payload")
                return {"status": "error", "message": "Missing blink_order_id or status"}

            # Get admin user for proper context
            admin_user = request.env.ref('base.user_admin').id
            admin_env = request.env(user=admin_user)

            # Find company by branch_id if provided
            company = None
            if branch_id:
                company = admin_env['res.company'].sudo().search([('company_registry', '=', branch_id)], limit=1)
                if not company:
                    _logger.warning(f"⚠️ Company not found for branch_id: {branch_id}")
                    return {"status": "error", "message": "Company not found for this branch"}
            else:
                # Search for the order log to get branch_id and determine the company
                _logger.info(f"🔍 branch_id missing in payload, searching order log for blink_order_id: {blink_order_id}")
                order_log = admin_env['blink.order.log'].sudo().search([
                    ('blink_id', '=', blink_order_id)
                ], limit=1)
                if not order_log:
                    _logger.warning(f"⚠️ No order log found for blink_order_id: {blink_order_id}")
                    return {"status": "error", "message": "Order not found in system"}
                bind_blink_order_log(order_log)
                
                # Get branch_id from order log
                if order_log.branch_id:
                    branch_id = order_log.branch_id
                    _logger.info(f"✅ Retrieved branch_id from order log: {branch_id}")
                    
                    # Find company using branch_id from log
                    company = admin_env['res.company'].sudo().search([('company_registry', '=', branch_id)], limit=1)
                    if company:
                        _logger.info(f"✅ Company found using branch_id from log: {company.name} (ID: {company.id})")
                
                # If still no company, try to determine from linked sale order
                if not company:
                    _logger.info("🔍 Attempting to find company from linked sale order")
                    sale_tmp = None
                    try:
                        if order_log.order_id:
                            try:
                                oid = int(order_log.order_id)
                                sale_tmp = admin_env['sale.order'].sudo().browse(oid)
                                if not sale_tmp.exists():
                                    sale_tmp = None
                            except Exception:
                                sale_tmp = None

                        # Fallback searches
                        if not sale_tmp and order_log.order_name:
                            sale_tmp = admin_env['sale.order'].sudo().search([('name', '=', order_log.order_name)], limit=1)
                        if not sale_tmp:
                            sale_tmp = admin_env['sale.order'].sudo().search([('blink_order_id', '=', blink_order_id)], limit=1)

                        if sale_tmp:
                            company = sale_tmp.company_id
                            _logger.info(f"✅ Company found from sale order: {company.name} (ID: {company.id})")
                    except Exception:
                        company = None

                if not company:
                    _logger.warning(f"⚠️ Company not found for blink_order_id: {blink_order_id}")
                    return {"status": "error", "message": "Company not found for this branch"}

            _logger.info(f"✅ Company found: {company.name} (ID: {company.id})")

            # Find the order log
            _logger.info("🔍 Step 2: Finding order log")
            order_log = admin_env['blink.order.log'].sudo().with_company(company).search([
                ('blink_id', '=', blink_order_id)
            ], limit=1)

            if not order_log:
                _logger.error(f"❌ Order log not found for blink_order_id: {blink_order_id}")
                return {"status": "error", "message": "Order log not found"}
            bind_blink_order_log(order_log)

            _logger.info(f"✅ Order log found - ID: {order_log.id}, Order: {order_log.order_name}")

            # Process based on status
            _logger.info(f"� Step 3: Processing status change - Status Code: {status}")
            sale_order = None
            try:
                status_code = int(status)
            except (TypeError, ValueError):
                status_code = status

            if status_code == 1:  # Accepted
                _logger.info("✅ Status is ACCEPTED - Creating and confirming Sale Order")
                try:
                    # For status=1, sale order doesn't exist yet - it will be created in _process_accepted_order
                    sale_order = self._process_accepted_order(admin_env, None, order_log, company)
                    if not sale_order:
                        _logger.error("❌ Failed to create sale order from accepted status")
                        return {"status": "error", "message": "Failed to create sale order"}
                    _logger.info(f"✅ Sale Order created and confirmed - ID: {sale_order.id}, Name: {sale_order.name}")
                except Exception as process_error:
                    _logger.exception(f"❌ Error processing accepted order: {str(process_error)}")
                    order_log.sudo().write({
                        'remarks': f"Error processing accepted status: {str(process_error)}"
                    })
                    return {"status": "error", "message": str(process_error)}
                    
            elif status_code == 6:  # Ready
                _logger.info("✅ Status is READY - Updating status")
                sale_order = self._find_sale_order(admin_env, order_log, blink_order_id, company)
                try:
                    order_log.sudo().write({
                        'status': 'ready',
                        'remarks': (order_log.remarks or '') + " | Status updated to Ready"
                    })
                    if sale_order:
                        sale_order.sudo().write({'blink_order_status': '6'})
                    _logger.info("✅ Order marked as ready")
                except Exception as ready_error:
                    _logger.exception(f"❌ Error updating ready status: {str(ready_error)}")

            elif status_code == 2:  # Dispatched
                _logger.info("🚚 Status is DISPATCHED - Updating status")
                # Find the sale order for status updates
                sale_order = self._find_sale_order(admin_env, order_log, blink_order_id, company)
                delivery_validated = False
                if sale_order:
                    delivery_validated = self._validate_sale_delivery(sale_order)
                try:
                    dispatch_remarks = (order_log.remarks or '') + " | Status updated to Dispatched"
                    if sale_order:
                        if delivery_validated:
                            dispatch_remarks += " | Delivery validated/confirmed from Blink dispatch"
                        else:
                            dispatch_remarks += " | Delivery validation skipped or failed from Blink dispatch"
                    order_log.sudo().write({
                        'status': 'dispatched',
                        'remarks': dispatch_remarks
                    })
                    if sale_order:
                        sale_order.sudo().write({'blink_order_status': '2'})
                    _logger.info("✅ Order marked as dispatched")
                except Exception as dispatch_error:
                    _logger.exception(f"❌ Error updating dispatch status: {str(dispatch_error)}")

            elif status_code == 3:  # Delivered
                _logger.info("📦 Status is DELIVERED - Updating status")
                # Find the sale order for status updates
                sale_order = self._find_sale_order(admin_env, order_log, blink_order_id, company)
                # Try updating status log
                try:
                    order_log.sudo().write({
                        'status': 'delivered',
                        'remarks': (order_log.remarks or '') + " | Status updated to Delivered"
                    })
                    if sale_order:
                        sale_order.sudo().write({'blink_order_status': '3'})
                    _logger.info("✅ Order marked as delivered")
                except Exception as delivered_error:
                    _logger.exception(f"❌ Error updating delivered status: {str(delivered_error)}")

                # Create invoices on Delivered status
                if sale_order:
                    try:
                        _logger.info("🧾 Creating invoice for delivered order ID: %s", sale_order.id)
                        if not sale_order.invoice_ids.filtered(lambda i: i.state != 'cancel'):
                            invoice = sale_order._create_invoices()
                            invoice.action_post()
                            _logger.info("✅ Invoice created and posted: %s", invoice.id)
                        else:
                            _logger.info("ℹ️ Invoice already exists for order %s", sale_order.name)

                        if sale_order.order_type == 'DELIVERY':
                            _logger.info("🚚 Order type is DELIVERY - Auto-processing payment")
                            self._process_payment(admin_env, sale_order, order_log, company)
                        else:
                            _logger.info("🏪 Order type is PICKUP - Payment will be handled manually")

                    except Exception as invoice_error:
                        _logger.exception(f"❌ Error creating invoice on delivery: {str(invoice_error)}")

            elif status_code == 4:  # Cancelled
                _logger.info("❌ Status is CANCELLED - Updating status")
                # Find the sale order for status updates
                sale_order = self._find_sale_order(admin_env, order_log, blink_order_id, company)

                # Extended Cancellation Logic (Return Deliveries + Cancel SO)
                # Only if channel is NOT 'foodpanda'
                if sale_order and order_log.response:
                    try:
                        resp_json = json.loads(order_log.response)
                        channel_name = str(resp_json.get('channel', '')).lower().strip()
                        
                        # Check strictly if it is NOT foodpanda
                        if 'foodpanda' not in channel_name and 'food panda' not in channel_name:
                             _logger.info(f"🚫 Channel is '{channel_name}' (not foodpanda) - Triggering Full Cancellation & Return")
                             
                             # 1. Return Deliveries
                             self._return_deliveries(admin_env, sale_order)
                             
                             # 2. Cancel Sale Order
                             if sale_order.state != 'cancel':
                                 sale_order.action_cancel()
                                 _logger.info(f"✅ Sale order {sale_order.name} cancelled")
                             else:
                                 _logger.info(f"ℹ️ Sale order {sale_order.name} is already cancelled")

                    except Exception as auto_cancel_error:
                        _logger.exception(f"❌ Failed to auto-cancel/return: {str(auto_cancel_error)}")

                try:
                    order_log.sudo().write({
                        'status': 'cancelled',
                        'remarks': (order_log.remarks or '') + " | Order cancelled by Blink"
                    })
                    if sale_order:
                        sale_order.sudo().write({'blink_order_status': '4'})
                    _logger.info("✅ Order marked as cancelled")
                except Exception as cancel_error:
                    _logger.exception(f"❌ Error updating cancelled status: {str(cancel_error)}")

            else:
                _logger.warning(f"⚠️ Unknown status code: {status}")

            _logger.info(f"🎉 ========== BLINK STATUS WEBHOOK PROCESSED SUCCESSFULLY ==========")
            return {
                "status": "success",
                "message": "Status updated successfully",
                "order_id": sale_order.id if sale_order else False,
                "order_name": sale_order.name if sale_order else False
            }

        except Exception as e:
            _logger.exception("🔥 ========== CRITICAL ERROR IN BLINK STATUS WEBHOOK ==========")
            _logger.error(f"💥 Final error catch: {str(e)}")
            _logger.error(f"📋 Error type: {type(e).__name__}")
            
            return {
                "status": "error",
                "message": str(e),
                "error_type": type(e).__name__
            }

    def _find_sale_order(self, admin_env, order_log, blink_order_id, company):
        """Helper method to find existing sale order"""
        _logger.info(f"🔍 Searching for sale order - blink_order_id: {blink_order_id}")
        sale_order = None
        try:
            if order_log.order_id:
                try:
                    oid = int(order_log.order_id)
                    sale_order = admin_env['sale.order'].sudo().with_company(company).browse(oid)
                    if not sale_order.exists():
                        sale_order = None
                except Exception:
                    sale_order = None

            if not sale_order and order_log.order_name:
                sale_order = admin_env['sale.order'].sudo().with_company(company).search([('name', '=', order_log.order_name)], limit=1)

            if not sale_order:
                sale_order = admin_env['sale.order'].sudo().with_company(company).search([('blink_order_id', '=', blink_order_id)], limit=1)
            
            if sale_order:
                _logger.info(f"✅ Sale order found - ID: {sale_order.id}, Name: {sale_order.name}")
            else:
                _logger.warning(f"⚠️ Sale order not found for blink_order_id: {blink_order_id}")
        except Exception as e:
            _logger.exception(f"❌ Error finding sale order: {str(e)}")
            sale_order = None
        
        return sale_order

    def _validate_sale_delivery(self, sale_order):
        """Validate pending delivery pickings for a Blink sale order.

        Done and cancelled pickings are left untouched so repeated dispatch
        webhooks stay idempotent.
        """
        _logger.info("🚚 Checking delivery validation for sale order %s", sale_order.name)

        try:
            pickings = sale_order.picking_ids
            if not pickings:
                _logger.warning("⚠️ No delivery pickings found for sale order %s", sale_order.name)
                return False

            pending_pickings = pickings.filtered(lambda picking: picking.state not in ('done', 'cancel'))
            if not pending_pickings:
                _logger.info("ℹ️ All delivery pickings are already validated for sale order %s", sale_order.name)
                return True

            validation_ok = True
            for picking in pending_pickings:
                _logger.info("🔄 Processing picking %s (state=%s)", picking.name, picking.state)

                picking.action_assign()
                _logger.info("📦 Picking %s after assign (state=%s)", picking.name, picking.state)

                for move in picking.move_ids_without_package.filtered(lambda stock_move: stock_move.state not in ('done', 'cancel')):
                    if float_compare(
                        move.quantity,
                        move.product_uom_qty,
                        precision_rounding=move.product_uom.rounding,
                    ) != 0:
                        move.quantity = move.product_uom_qty

                res = picking.with_context(skip_immediate=True, skip_backorder=True, skip_sms=True).button_validate()

                if isinstance(res, dict) and res.get('res_model'):
                    _logger.warning("button_validate returned an action %s, attempting to process wizard", res.get('res_model'))
                    wizard = sale_order.env[res['res_model']].with_context(res.get('context', {})).create({})
                    if hasattr(wizard, 'process'):
                        wizard.process()
                    elif hasattr(wizard, 'process_cancel_backorder'):
                        wizard.process_cancel_backorder()

                picking.invalidate_recordset()
                if picking.state == 'done':
                    _logger.info("✅ Delivery validated: %s", picking.name)
                else:
                    validation_ok = False
                    _logger.warning("⚠️ Delivery not validated for %s. Current state: %s", picking.name, picking.state)

            return validation_ok

        except Exception:
            _logger.exception("❌ Delivery validation failed for %s", sale_order.name)
            return False

    #talha start taskid: 33082
    def _get_or_create_pricelist_price(self, admin_env, pricelist, product, price, company):
        _logger.info(f"💰 [PRICELIST FLOW] _get_or_create_pricelist_price CALLED")
        _logger.info(f"💰 [PRICELIST FLOW]   → pricelist: {pricelist.name if pricelist else None} (ID: {pricelist.id if pricelist else None})")
        _logger.info(f"💰 [PRICELIST FLOW]   → product: {product.display_name} (ID: {product.id}, default_code: {product.default_code})")
        _logger.info(f"💰 [PRICELIST FLOW]   → incoming price from Blink API: {price}")
        _logger.info(f"💰 [PRICELIST FLOW]   → product.lst_price (product variant price): {product.lst_price}")
        _logger.info(f"💰 [PRICELIST FLOW]   → company: {company.name} (ID: {company.id})")

        if not pricelist:
            _logger.warning("⚠️ [PRICELIST FLOW]   → pricelist is None, returning 0")
            return 0

        PricelistItem = admin_env['product.pricelist.item'].sudo()

        # Search for existing pricelist item for this product
        item = PricelistItem.with_company(company).search([
            ('pricelist_id', '=', pricelist.id),
            ('product_id', '=', product.id)
        ], limit=1)

        if not item:
            _logger.info(f"💰 [PRICELIST FLOW]   → NO existing pricelist item found — CREATING NEW ONE")
            item = PricelistItem.with_company(company).create({
                'pricelist_id': pricelist.id,
                'applied_on': '0_product_variant',
                'product_id': product.id,
                'compute_price': 'fixed',
                'fixed_price': price,
            })
            _logger.info(f"💰 [PRICELIST FLOW]   → Pricelist item created — ID: {item.id}, fixed_price set to: {item.fixed_price}")
        else:
            _logger.info(f"💰 [PRICELIST FLOW]   → EXISTING pricelist item found — ID: {item.id}")
            _logger.info(f"💰 [PRICELIST FLOW]   → OLD fixed_price: {item.fixed_price}")
            _logger.info(f"💰 [PRICELIST FLOW]   → UPDATING fixed_price to: {price}")
            item.fixed_price = price
            _logger.info(f"💰 [PRICELIST FLOW]   → NEW fixed_price: {item.fixed_price}")

        _logger.info(f"💰 [PRICELIST FLOW]   → RETURNING fixed_price: {item.fixed_price}")
        return item.fixed_price
    #talha end taskid: 33082

    def _get_delivery_pricelist_price(self, admin_env, product, company):
        """Get price for a product from the 'Delivery THE POTATO FACTORY INTERNATIONAL (PVT) LIMITED' pricelist.
        This pricelist is maintained separately and NOT synced from Blink orders.
        Returns the fixed_price from the pricelist item, or product.lst_price as fallback.
        """ 
        _logger.info(f"💰 [DELIVERY PRICELIST] ========== GETTING PRICE FROM DELIVERY PRICELIST ==========")
        _logger.info(f"💰 [DELIVERY PRICELIST]   → product: {product.display_name} (ID: {product.id}, default_code: {product.default_code})")
        _logger.info(f"💰 [DELIVERY PRICELIST]   → product.lst_price (fallback): {product.lst_price}")
        _logger.info(f"💰 [DELIVERY PRICELIST]   → company: {company.name} (ID: {company.id})")
        # Bilal Saeed 36980
        # Search for the delivery pricelist
        delivery_pricelist = admin_env['product.pricelist'].sudo().search([
            ('name', '=', 'Delivery THE POTATO FACTORY INTERNATIONAL (PVT) LIMITED'),
            ('company_id', '=', 2),
            ('company_id.name', '=', 'THE POTATO FACTORY INTERNATIONAL (PVT) LIMITED')
        ], limit=1)
        # Bilal Saeed 36980

        if not delivery_pricelist:
            _logger.warning(f"⚠️ [DELIVERY PRICELIST]   → Delivery pricelist NOT FOUND — using product.lst_price as fallback: {product.lst_price}")
            return product.lst_price

        _logger.info(f"💰 [DELIVERY PRICELIST]   → Delivery pricelist FOUND — ID: {delivery_pricelist.id}")

        # Bilal Saeed 36980
        # Search for pricelist item for this product
        PricelistItem = admin_env['product.pricelist.item'].sudo()
        item = PricelistItem.with_company(company).search([
            ('pricelist_id', '=', delivery_pricelist.id),
            '|',
            ('product_id', '=', product.id),
            ('product_tmpl_id', '=', product.product_tmpl_id.id)
        ], limit=1)
        # Bilal Saeed 36980

        if not item:
            _logger.warning(f"⚠️ [DELIVERY PRICELIST]   → NO pricelist item found for this product — using product.lst_price as fallback: {product.lst_price}")
            return product.lst_price

        _logger.info(f"💰 [DELIVERY PRICELIST]   → Pricelist item found — ID: {item.id}, fixed_price: {item.fixed_price}")
        _logger.info(f"💰 [DELIVERY PRICELIST]   → RETURNING fixed_price: {item.fixed_price}")
        return item.fixed_price
    #talha end delivery pricelist helper

    def _process_accepted_order(self, admin_env, sale_order, order_log, company):
        """Process order when status is accepted: confirm, create delivery, invoice, and payment"""
        _logger.info("🔄 Processing ACCEPTED order")

        try:
            # Step 0: Create Sale Order if missing (Delayed Creation)
            if not sale_order:
                _logger.info("⚠️ Sale Order not found - Attempting to create from Order Log")
                if not order_log.response:
                    raise UserError("No response data in order log to create order")
                
                data = json.loads(order_log.response)
                tracker = order_log.tracker_id
                if not tracker:
                     _logger.warning("⚠️ Tracker missing on log, attempting to find.")
                     # Fallback logic if needed, or raise
                     raise UserError("Tracker missing on order log")

                # Customer Processing
                customer_name = data.get('customer_name', 'Unknown Customer')
                customer_phone = data.get('customer_phone', '')
                customer_address = data.get('customer_address_description', '')
                
                # Check/Create Blink Customer
                blink_customer = admin_env['blink.customer'].sudo().with_company(company).search([
                    ('tracker_id', '=', tracker.id),
                    ('name', '=', customer_name),
                    ('contact', '=', customer_phone),
                ], limit=1)

                if not blink_customer:
                     blink_customer = admin_env['blink.customer'].sudo().with_company(company).create({
                        'tracker_id': tracker.id,
                        'name': customer_name,
                        'contact': customer_phone,
                        'address': customer_address,
                    })

                # Bilal Saeed 
                # Partner Processing
                partner = admin_env['res.partner'].sudo().search([
                    ('name', '=', customer_name),
                    '|', ('company_id', '=', False), ('company_id', '=', company.id)
                ], order='company_id desc', limit=1)
                # Bilal Saeed 

                
                if not partner:
                    partner = admin_env['res.partner'].sudo().with_company(company).create({
                        'name': customer_name,
                        'phone': customer_phone,
                        'email': data.get('customer_email', ''),
                        'street': customer_address,
                        'city': data.get('area_name', ''),
                        'company_id': company.id,
                    })

                # Sales Channel
                channel_name = data.get('channel', '')
                sales_channel = admin_env['blink.sales.channel'].sudo().with_company(company).search([
                    ('name', '=', channel_name)
                ], limit=1)
                if not sales_channel:
                    sales_channel = admin_env['blink.sales.channel'].sudo().with_company(company).create({
                        'name': channel_name
                    })

                # Bilal Saeed 35402
                # Fiscal Position Selection
                payment_method_raw = data.get('payment_method', '')
                payment_method = 'Card' if 'Card' in payment_method_raw else 'Cash' if 'Cash' in payment_method_raw else 'Bank' if 'Bank' in payment_method_raw else 'Online' if 'Online' in payment_method_raw else 'Cash'
                # Bilal Saeed 35402
                fiscal_position = admin_env['account.fiscal.position'].sudo().search([
                    ('taxation_dept', '=', company.taxation_dept),
                    ('payment_method', '=', payment_method)
                ], limit=1)
                # Bilal Saeed 35402
                
                if fiscal_position:
                    _logger.info(f"✅ Matching Fiscal Position found: {fiscal_position.name} (ID: {fiscal_position.id})")
                else:
                    _logger.warning(f"⚠️ No matching Fiscal Position found for taxation_dept: {company.taxation_dept} and payment_method: {payment_method}")
                # Bilal Saeed 35402

                # Products
                product_lines = data.get('products', [])
                odoo_order_lines = []
                missing_products = []
                combo_structures = []
                has_combo_products = False  # Track if order has combo products

                #talha start taskid: 33082
                # Bilal Saeed
                _logger.info("💰 [PRICELIST FLOW] ========== STARTING PRICELIST LOOKUP FOR BLINK ORDER ==========")
                pricelist = admin_env['product.pricelist'].sudo().search([
                    ('name', '=', 'Blink Orders'),
                    '|', ('company_id', '=', False), ('company_id', '=', company.id)
                ], order='company_id desc', limit=1)

                if not pricelist:
                    # Bilal Saeed
                    _logger.info("💰 [PRICELIST FLOW] 'Blink Orders' pricelist NOT FOUND — Creating new pricelist")
                    pricelist = admin_env['product.pricelist'].sudo().with_company(company).with_context(no_sync=True).create({
                        'name': 'Blink Orders',
                        'company_id': company.id,
                    })
                    # Bilal Saeed
                    _logger.info(f"💰 [PRICELIST FLOW] 'Blink Orders' pricelist CREATED — ID: {pricelist.id}, company: {company.name}")
                else:
                    _logger.info(f"💰 [PRICELIST FLOW] 'Blink Orders' pricelist FOUND — ID: {pricelist.id}, company: {company.name}")
                    # Log all existing pricelist items for this pricelist
                    existing_items = admin_env['product.pricelist.item'].sudo().search([
                        ('pricelist_id', '=', pricelist.id)
                    ])
                    _logger.info(f"💰 [PRICELIST FLOW]   → Existing pricelist items count: {len(existing_items)}")
                    for pItem in existing_items:
                        _logger.info(f"💰 [PRICELIST FLOW]   → Item: product={pItem.product_id.display_name} (ID: {pItem.product_id.id}), fixed_price={pItem.fixed_price}, compute_price={pItem.compute_price}")

                # Bilal Saeed

                #talha end taskid: 33082

                for prod in product_lines:
                    product_name = prod.get('name', 'Unknown Product').strip()
                    blink_product_id = prod.get('blink_product_id', '')
                    quantity = float(prod.get('quantity', 1))

                    # Use item_price as base price and unit_price as fallback
                    item_price = float(prod.get('item_price', prod.get('unit_price', 0.0)))
                    unit_price = float(prod.get('unit_price', 0.0))
                    total_price = quantity * unit_price

                    _logger.info(f"💰 [PRICELIST FLOW] ========== PROCESSING PRODUCT: {product_name} ==========")
                    _logger.info(f"💰 [PRICELIST FLOW]   → Blink API raw data: item_price={item_price}, unit_price={unit_price}, quantity={quantity}")
                    _logger.info(f"💰 [PRICELIST FLOW]   → Calculated total_price (qty * unit_price): {total_price}")

                    # Bilal Saeed 
                    blink_product_id_var = str(prod.get('product_id', '')).strip()
                    # Check/Create Blink Product
                    blink_product = admin_env['blink.product'].sudo().with_company(company).search([
                        ('tracker_id', '=', tracker.id),
                        ('blink_product_id', '=', blink_product_id_var),
                    ], limit=1)
                    if not blink_product:
                        blink_product = admin_env['blink.product'].sudo().with_company(company).create({
                            'tracker_id': tracker.id,
                            'name': product_name,
                            'blink_product_id': blink_product_id,
                            'quantity': quantity,
                            'unit_price': unit_price,
                            'total_price': total_price,
                        })
                    # Bilal Saeed 


                    # Bilal Saeed 
                    # Find Odoo Product strictly by default_code
                    blink_product_id_var = str(prod.get('product_id', '')).strip()
                    odoo_product = False
                    
                    if blink_product_id_var:
                        # Bilal Saeed Product searching strictly by default_code
                        odoo_product = admin_env['product.product'].sudo().search([
                            ('default_code', '=', blink_product_id_var)
                        ], order='id desc', limit=1)
                        
                        if odoo_product:
                            # Bilal Saeed: Fix for bi_product_secondary_uom crash
                            if hasattr(odoo_product, 'secondary_uom') and odoo_product.secondary_uom and not odoo_product.secondary_uom_id:
                                _logger.info(f"🔧 Fixing inconsistent secondary UOM for product: {odoo_product.display_name}")
                                odoo_product.sudo().write({'secondary_uom': False})
                            
                            if not odoo_product.uom_id:
                                _logger.error(f"❌ Product found but missing UOM: {odoo_product.display_name}")
                                odoo_product = False
                            # Bilal Saeed
                        
                        if not odoo_product:
                            _logger.error(f"❌ Product ID missing in Odoo: {blink_product_id_var} ({product_name})")
                            missing_products.append(product_name)
                            continue
                    # Bilal Saeed 
                            
                    if odoo_product:
                        _logger.info(f"✅ Product found - Odoo Product ID: {odoo_product.id}")
                        _logger.info(f"💰 [PRICELIST FLOW]   → Odoo product details: display_name='{odoo_product.display_name}', lst_price={odoo_product.lst_price}, default_code={odoo_product.default_code}")

                        is_combo = getattr(odoo_product, 'type', '') == 'combo' or getattr(odoo_product, 'is_combo', False)
                        _logger.info(f"💰 [PRICELIST FLOW]   → Product is_combo: {is_combo}")

                        valid_options = []
                        total_non_addon_delivery_price = 0.0

                        for opt in prod.get('options', []):
                            opt_name = opt.get('name', '').strip()
                            opt_qty = float(opt.get('quantity', 1))
                            opt_price = float(opt.get('unit_price', 0.0))

                            # Skip if it's just a repetition of the parent name with 0 price (Blink artifact) AND no ID
                            if opt_name == product_name and opt_price == 0 and not opt.get('modifier_option_id'):
                                continue
                            if not opt_name:
                                continue

                            # Find Odoo Option strictly by default_code
                            blink_opt_id_var = str(opt.get('modifier_option_id', '')).strip()
                            odoo_opt_product = False

                            if blink_opt_id_var:
                                odoo_opt_product = admin_env['product.product'].sudo().search([
                                    ('default_code', '=', blink_opt_id_var)
                                ], order='id desc', limit=1)

                                if odoo_opt_product:
                                    if hasattr(odoo_opt_product, 'secondary_uom') and odoo_opt_product.secondary_uom and not odoo_opt_product.secondary_uom_id:
                                        _logger.info(f"🔧 Fixing inconsistent secondary UOM for option: {odoo_opt_product.display_name}")
                                        odoo_opt_product.sudo().write({'secondary_uom': False})
                                    if not odoo_opt_product.uom_id:
                                        _logger.error(f"❌ Option found but missing UOM: {odoo_opt_product.display_name}")
                                        odoo_opt_product = False

                            if not odoo_opt_product:
                                _logger.error(f"❌ Option product missing in Odoo: {opt_name}")
                                missing_products.append(opt_name)
                                continue

                            combo_item = odoo_product.product_tmpl_id.combo_ids.combo_item_ids.filtered(
                                lambda combo_line: combo_line.product_id.id == odoo_opt_product.id
                            )[:1]
                            is_addon_option = bool(combo_item and combo_item.combo_id.is_addon)
                            combo_extra_price = combo_item.extra_price if combo_item else 0.0
                            child_delivery_price = (
                                self._get_delivery_pricelist_price(admin_env, odoo_opt_product, company)
                                if is_combo
                                else odoo_opt_product.lst_price
                            )

                            valid_options.append({
                                'product': odoo_opt_product,
                                'qty': opt_qty,
                                'price': opt_price,
                                'name': opt_name,
                                'is_addon': is_addon_option,
                                'combo_extra_price': combo_extra_price,
                                'delivery_pricelist_price': child_delivery_price,
                            })
                            if not is_addon_option:
                                total_non_addon_delivery_price += child_delivery_price * opt_qty
                            _logger.info(
                                f"💰 [COMBO FIX]   → Valid option added: {opt_name}, "
                                f"delivery_pricelist_price={child_delivery_price}, qty={opt_qty}, "
                                f"is_addon={is_addon_option}, combo_extra_price={combo_extra_price}, "
                                f"contributing to total_non_addon_delivery_price={total_non_addon_delivery_price}"
                            )

                        _logger.info(
                            f"💰 [COMBO FIX]   → Finished collecting options for {product_name}: "
                            f"is_combo={is_combo}, valid_options_count={len(valid_options)}, "
                            f"total_non_addon_delivery_price={total_non_addon_delivery_price}"
                        )

                        # Add main product line
                        parent_index = len(odoo_order_lines)
                        
                        # For combo products, get price from delivery pricelist instead of Blink-synced pricelist
                        # This prevents Blink order prices from overwriting the maintained delivery pricelist
                        if is_combo:
                            _logger.info(f"💰 [COMBO FIX]   → This is a COMBO product, getting price from DELIVERY PRICELIST instead of Blink pricelist")
                            _logger.info(f"💰 [COMBO FIX]   → Calling _get_delivery_pricelist_price for: {odoo_product.display_name}")
                            item_price = self._get_delivery_pricelist_price(admin_env, odoo_product, company)
                            _logger.info(f"💰 [COMBO FIX]   → Retrieved item_price from delivery pricelist: {item_price}")
                            _logger.info(f"💰 [COMBO FIX]   → Parent price will be 0, price ({item_price}) will be distributed to {len(valid_options)} children")
                            has_combo_products = True  # Mark that this order has combo products
                            price_unit = 0.0  # Will be set to 0 for parent line
                        else:
                            # For non-combo products, use the Blink-synced pricelist as before
                            _logger.info(f"💰 [PRICELIST FLOW]   → CALLING _get_or_create_pricelist_price with: product={odoo_product.display_name}, item_price from Blink={item_price}")
                            price_unit = self._get_or_create_pricelist_price(admin_env, pricelist, odoo_product, item_price, company)
                            _logger.info(f"💰 [PRICELIST FLOW]   → RETURNED price_unit from _get_or_create_pricelist_price: {price_unit}")

                        _logger.info(f"💰 [PRICELIST FLOW]   → is_combo={is_combo}, final price_unit will be: {price_unit}")

                        odoo_order_lines.append((0, 0, {
                            'product_id': odoo_product.id,
                            'product_uom_qty': quantity,
                            'qty_delivered': quantity,
                            'price_unit': price_unit, # 0 for combo parents so it doesn't double count
                            'product_uom': odoo_product.uom_id.id,
                            'name': product_name,
                        }))
                        _logger.info(f"💰 [PRICELIST FLOW]   → SALE ORDER LINE created with price_unit: {price_unit}")

                        if is_combo and valid_options:
                            combo_structures.append({
                                'parent_index': parent_index,
                                'children_count': len(valid_options)
                            })

                        # Distribute price and add options
                        remaining_base_price = float(item_price)
                        _logger.info(f"💰 [PRICELIST FLOW]   → Starting price distribution for options (is_combo={is_combo})")
                        _logger.info(f"💰 [PRICELIST FLOW]   → remaining_base_price (item_price): {remaining_base_price}, total_non_addon_delivery_price: {total_non_addon_delivery_price}")

                        if is_combo and valid_options:
                            _logger.info(f"💰 [COMBO FIX]   → ========== COMBO PRICE DISTRIBUTION START ==========")
                            _logger.info(f"💰 [COMBO FIX]   → Total combo price to distribute: {item_price}")
                            _logger.info(f"💰 [COMBO FIX]   → Number of child items: {len(valid_options)}")

                        non_addon_options = [opt for opt in valid_options if not opt.get('is_addon')]
                        addon_options = [opt for opt in valid_options if opt.get('is_addon')]

                        if is_combo and valid_options:
                            _logger.info(
                                f"💰 [COMBO FIX]   → Non-addon items: {len(non_addon_options)}, "
                                f"Addon items: {len(addon_options)}"
                            )

                        non_addon_idx = 0
                        for idx, opt_data in enumerate(valid_options):
                            opt_prod = opt_data['product']
                            opt_qty = opt_data['qty']
                            opt_extra_price = opt_data['price']
                            is_addon_option = opt_data.get('is_addon', False)
                            combo_extra_price = opt_data.get('combo_extra_price', 0.0)
                            child_delivery_price = opt_data.get('delivery_pricelist_price', opt_prod.lst_price)

                            # Blink pricelist must only reflect top-level order items.
                            # Options/modifiers are used for sale order pricing only.
                            _logger.info(
                                f"💰 [PRICELIST FLOW]     → Skipping pricelist sync for option: "
                                f"{opt_prod.display_name}, blink_extra_price={opt_extra_price}, "
                                f"combo_extra_price={combo_extra_price}"
                            )

                            child_price_unit = opt_extra_price
                            if is_combo:
                                if is_addon_option:
                                    child_price_unit = child_delivery_price
                                    _logger.info(
                                        f"💰 [COMBO FIX]     → Option [{opt_data['name']}] is addon, "
                                        f"using delivery pricelist price: {child_price_unit}"
                                    )
                                else:
                                    current_non_addon_idx = non_addon_idx
                                    non_addon_idx += 1
                                    if total_non_addon_delivery_price > 0:
                                        ratio = (child_delivery_price * opt_qty) / total_non_addon_delivery_price
                                        opt_share = round(item_price * ratio, 2)
                                        _logger.info(
                                            f"💰 [COMBO FIX]     → Option [{opt_data['name']}]: "
                                            f"delivery_pricelist_price={child_delivery_price}, qty={opt_qty}, ratio={ratio:.4f}, "
                                            f"opt_share={opt_share}"
                                        )
                                    else:
                                        opt_share = round(item_price / len(non_addon_options), 2) if non_addon_options else 0.0
                                        _logger.info(
                                            f"💰 [COMBO FIX]     → Option [{opt_data['name']}]: "
                                            f"total_non_addon_delivery_price is 0, using equal split, opt_share={opt_share}"
                                        )

                                    if current_non_addon_idx == len(non_addon_options) - 1:
                                        # Last non-addon item gets the remainder to avoid rounding issues
                                        opt_share = round(remaining_base_price, 2)
                                        _logger.info(
                                            f"💰 [COMBO FIX]     → Option [{opt_data['name']}]: "
                                            f"LAST NON-ADDON ITEM, assigning remainder: {opt_share}"
                                        )
                                    else:
                                        remaining_base_price -= opt_share
                                        _logger.info(
                                            f"💰 [COMBO FIX]     → Option [{opt_data['name']}]: "
                                            f"assigned {opt_share}, remaining_base_price now: {remaining_base_price}"
                                        )

                                    # opt_share is the child share for one parent combo unit.
                                    # The sale line quantity already scales by parent combo quantity.
                                    line_qty = opt_qty * quantity
                                    distributed_price_unit = opt_share / opt_qty if opt_qty > 0 else 0
                                    child_price_unit = distributed_price_unit + combo_extra_price

                                    _logger.info(
                                        f"💰 [COMBO FIX]     → Option [{opt_data['name']}]: "
                                        f"opt_share={opt_share}, opt_qty={opt_qty}, parent_qty={quantity}, line_qty={line_qty}, "
                                        f"combo_extra_price={combo_extra_price}"
                                    )
                                    _logger.info(
                                        f"💰 [COMBO FIX]     → Option [{opt_data['name']}]: "
                                        f"FINAL child_price_unit={child_price_unit} "
                                        f"(calculated as: {distributed_price_unit} + {combo_extra_price})"
                                    )

                            odoo_order_lines.append((0, 0, {
                                'product_id': opt_prod.id,
                                'product_uom_qty': opt_qty * quantity,
                                'qty_delivered': opt_qty * quantity,
                                'price_unit': child_price_unit,
                                'product_uom': opt_prod.uom_id.id,
                                'name': opt_data['name'],
                            }))
                            _logger.info(f"💰 [PRICELIST FLOW]     → Option SALE ORDER LINE created: product={opt_data['name']}, price_unit={child_price_unit}")

                        if is_combo and valid_options:
                            combo_line_total = sum(line[2].get('price_unit', 0) * line[2].get('product_uom_qty', 1) for line in odoo_order_lines[parent_index:parent_index + len(valid_options) + 1])
                            addon_line_total = sum(
                                line[2].get('price_unit', 0) * line[2].get('product_uom_qty', 1)
                                for line, opt_data in zip(
                                    odoo_order_lines[parent_index + 1:parent_index + len(valid_options) + 1],
                                    valid_options,
                                )
                                if opt_data.get('is_addon')
                            )
                            combo_extra_total = sum(
                                opt_data.get('combo_extra_price', 0.0)
                                * opt_data.get('qty', 1)
                                * quantity
                                for opt_data in valid_options
                                if not opt_data.get('is_addon')
                            )
                            _logger.info(f"💰 [COMBO FIX]   → ========== COMBO PRICE DISTRIBUTION END ==========")
                            _logger.info(
                                f"💰 [COMBO FIX]   → Total combo lines amount: {combo_line_total} "
                                f"(combo base target={item_price}, combo extra total={combo_extra_total}, "
                                f"addon total={addon_line_total})"
                            )
                    # Bilal Saeed 

                # Delivery Charges and Promos (Moved out of product loop!)
                delivery_charges = float(data.get('delivery_charges', 0.0))
                if delivery_charges > 0:
                    _logger.info(f"🚚 Adding delivery charges line: {delivery_charges}")
                    delivery_product = request.env['product.product'].sudo().search([
                        ('name', '=', 'blink delivery charges')
                    ], limit=1)
                    if not delivery_product:
                        _logger.warning("⚠️ Product 'Blink Delivery Charges' not found in Odoo")
                    else:
                        odoo_order_lines.append((0, 0, {
                            'product_id': delivery_product.id,
                            'product_uom_qty': 1,
                            'qty_delivered': 1,
                            'price_unit': delivery_charges,
                            'product_uom': delivery_product.uom_id.id,
                            'name': delivery_product.name,
                        }))

                promo_code = data.get('promo_code')
                promo_discount = float(data.get('promo_discount', 0.0))
                if promo_code and promo_discount > 0:
                    _logger.info(f"🎁 Adding promo discount: {promo_code} ({promo_discount})")
                    promo_product = admin_env['product.product'].sudo().with_company(company).search([
                        ('name', '=', promo_code),
                        '|', ('company_id', '=', False), ('company_id', '=', company.id)
                    ], limit=1)
                    if not promo_product:
                        _logger.info(f"🆕 Creating promo product: {promo_code}")
                        uom_unit = admin_env.ref('uom.product_uom_unit', raise_if_not_found=False)
                        promo_product = admin_env['product.product'].sudo().with_company(company).create({
                            'name': promo_code,
                            'type': 'service',
                            'list_price': 0.0,
                            'default_code': promo_code,
                            'company_id': company.id,
                            'uom_id': uom_unit.id if uom_unit else False,
                            'uom_po_id': uom_unit.id if uom_unit else False,
                            'taxes_id': [(6, 0, [])],
                            'responsible_id': False,
                        })
                    odoo_order_lines.append((0, 0, {
                        'product_id': promo_product.id,
                        'product_uom_qty': 1,
                        'price_unit': -promo_discount,
                        'name': f"Discount: {promo_code}",
                    }))

                # Bilal Saeed - Proceed if at least one line is valid
                if not odoo_order_lines:
                    _logger.warning(f"🚨 No products matched in Odoo for status update: {missing_products}")
                    raise UserError(f"No products found in Odoo matching IDs: {', '.join(missing_products) if missing_products else 'None'}")

                if missing_products:
                    _logger.warning(f"⚠️ Some products were missing and skipped: {missing_products}")

                # Create Sale Order
                blink_order_id = data.get('blink_order_id')
                order_key = data.get('order_key')
                order_date = data.get('created_at')
                # payment_method = data.get('payment_method', '') # Bilal Saeed 35402
                order_type = data.get('type', '')
                total_price = float(data.get('total_price', 0.0))

                # For combo products, we MUST NOT use pricelist as it will override our manually set prices
                if has_combo_products:
                    _logger.info(f"💰 [COMBO FIX] → COMBO PRODUCTS DETECTED - Disabling pricelist to prevent price override")
                    _logger.info(f"💰 [COMBO FIX] → Original pricelist was: {pricelist.name if pricelist else None} (ID: {pricelist.id if pricelist else None})")
                    _logger.info(f"💰 [COMBO FIX] → Setting pricelist_id to False - prices will be taken from order lines directly")
                    final_pricelist_id = False
                else:
                    _logger.info(f"💰 [COMBO FIX] → NO combo products detected - using pricelist: {pricelist.name if pricelist else None} (ID: {pricelist.id if pricelist else None})")
                    final_pricelist_id = pricelist.id if pricelist else False

                sale_order_data = {
                    'partner_id': partner.id,
                    'company_id': company.id,
                    'blink_order_id': blink_order_id,
                    'note': f"Blink Order: {order_key} | Payment: {payment_method}",
                    'amount_total': total_price,
                    'fiscal_position_id': fiscal_position.id if fiscal_position else False, # Bilal Saeed 35402
                    'order_line': odoo_order_lines,
                    'sales_channel_id': sales_channel.id,
                    'is_blink_order': True,
                    'payment_method': payment_method,
                    'order_type': order_type,
                    'blink_order_status': '1', # Accepted
                    'blink_order_key': order_key, #talha 33082
                    'pricelist_id': final_pricelist_id, #talha 33082 - Disabled for combo orders
                    'blink_order_date': order_date, #talha 36459
                }

                _logger.info(f"💰 [PRICELIST FLOW] ========== SALE ORDER CREATION SUMMARY ==========")
                _logger.info(f"💰 [PRICELIST FLOW]   → pricelist_id being set: {final_pricelist_id} (name: {pricelist.name if pricelist and final_pricelist_id else 'NONE - COMBO ORDER'})")
                _logger.info(f"💰 [PRICELIST FLOW]   → amount_total from Blink API: {total_price}")
                _logger.info(f"💰 [PRICELIST FLOW]   → Total order lines: {len(odoo_order_lines)}")
                for line_idx, line_data in enumerate(odoo_order_lines):
                    if isinstance(line_data, tuple) and len(line_data) == 3:
                        line_vals = line_data[2]
                        _logger.info(f"💰 [PRICELIST FLOW]     → Line[{line_idx}]: product_id={line_vals.get('product_id')}, name='{line_vals.get('name')}', price_unit={line_vals.get('price_unit')}, qty={line_vals.get('product_uom_qty')}")

                # IMPORTANT: For combo orders, we MUST skip pricelist computation
                # because it overrides our manually set prices
                if has_combo_products:
                    _logger.info(f"💰 [COMBO FIX]   → Creating sale order with context skip_pricelist=True to prevent price override")
                    sale_order = admin_env['sale.order'].sudo().with_company(company).with_context(skip_pricelist=True).create(sale_order_data)
                else:
                    sale_order = admin_env['sale.order'].sudo().with_company(company).create(sale_order_data)
                sale_order.name = "Blink_" + sale_order.name  # Prefix name with 'Blink_' #talha 33082
                _logger.info(f"✅ Sale Order created from log - ID: {sale_order.id}")

                # CRITICAL FIX: For combo orders, Odoo may still recompute prices from lst_price
                # We MUST re-apply our calculated prices AFTER creation
                if has_combo_products:
                    _logger.info(f"💰 [COMBO FIX]   → ========== POST-CREATION PRICE CORRECTION FOR COMBO ==========")
                    _logger.info(f"💰 [COMBO FIX]   → Sale order created, now forcing correct prices for combo lines")

                    # Re-read the order lines we just created and fix prices
                    created_lines = sale_order.order_line
                    _logger.info(f"💰 [COMBO FIX]   → Total order lines in created SO: {len(created_lines)}")

                    # Track which lines we've already matched to avoid duplicate matching
                    matched_line_ids = set()

                    for line_idx, line_data in enumerate(odoo_order_lines):
                        if isinstance(line_data, tuple) and len(line_data) == 3:
                            line_vals = line_data[2]
                            product_id = line_vals.get('product_id')
                            expected_price = line_vals.get('price_unit')
                            expected_qty = line_vals.get('product_uom_qty')

                            # Find the corresponding created line (excluding already matched ones)
                            matching_lines = created_lines.filtered(
                                lambda l: l.product_id.id == product_id 
                                and l.product_uom_qty == expected_qty 
                                and l.id not in matched_line_ids
                            )

                            if matching_lines:
                                # Take the first unmatched line
                                matching_line = matching_lines[0]
                                matched_line_ids.add(matching_line.id)

                                actual_price = matching_line.price_unit
                                if abs(actual_price - expected_price) > 0.01:
                                    _logger.warning(f"💰 [COMBO FIX]   → Line[{line_idx}] price OVERRIDE DETECTED!")
                                    _logger.warning(f"💰 [COMBO FIX]     → Expected: {expected_price}, Actual: {actual_price}")
                                    _logger.warning(f"💰 [COMBO FIX]     → Product: {matching_line.product_id.display_name}")
                                    _logger.info(f"💰 [COMBO FIX]     → FIXING price back to: {expected_price}")
                                    matching_line.sudo().write({'price_unit': expected_price})
                                    _logger.info(f"💰 [COMBO FIX]     → ✅ Price fixed! New price_unit: {matching_line.price_unit}")
                                else:
                                    _logger.info(f"💰 [COMBO FIX]   → Line[{line_idx}] price OK: {actual_price}")

                    _logger.info(f"💰 [COMBO FIX]   → ========== POST-CREATION PRICE CORRECTION COMPLETE ==========")

                # Log what Odoo actually computed for prices after creation
                _logger.info(f"💰 [PRICELIST FLOW] ========== POST-CREATION PRICE VERIFICATION ==========")
                _logger.info(f"💰 [PRICELIST FLOW]   → Sale Order: {sale_order.name}, pricelist_id: {sale_order.pricelist_id.name if sale_order.pricelist_id else None}")
                _logger.info(f"💰 [PRICELIST FLOW]   → amount_total (from Blink): {sale_order.amount_total}")
                for so_line in sale_order.order_line:
                    _logger.info(f"💰 [PRICELIST FLOW]     → SO Line: product={so_line.product_id.display_name}, price_unit={so_line.price_unit}, product_uom_qty={so_line.product_uom_qty}, price_subtotal={so_line.price_subtotal}")

                # Establish parent/child combo link
                if combo_structures:
                    created_lines = sale_order.order_line
                    for combo in combo_structures:
                        parent_index = combo['parent_index']
                        children_count = combo['children_count']
                        if parent_index < len(created_lines):
                            parent_line = created_lines[parent_index]
                            for i in range(1, children_count + 1):
                                child_index = parent_index + i
                                if child_index < len(created_lines):
                                    created_lines[child_index].sudo().write({'linked_line_id': parent_line.id})

                # Update Log with link
                order_log.sudo().write({
                    'order_id': sale_order.id,
                    'order_name': sale_order.name,
                })

            # Update status field to 1 if it exists
            if sale_order:
                sale_order.sudo().write({'blink_order_status': '1'})

            # Step 1: Confirm the sale order
            _logger.info("✅ Step 1: Confirming Sale Order")
            if sale_order.state not in ('sale', 'done'):
                sale_order.action_confirm()
                
                #talha start 36459
                # Update the SO and related records with the business date from the active POS session
                pos_session = request.env['pos.session'].sudo().with_company(company).search([('company_id', '=', company.id), ('state', '=', 'opened')], limit=1)
                if pos_session and pos_session.business_date:
                    business_date = pos_session.business_date
                    sale_order.write({'date_order': business_date})
                    sale_order.picking_ids.write({'scheduled_date': business_date})
                #talha end 36459
                
                _logger.info(f"✅ Sale Order confirmed - State: {sale_order.state}")
            else:
                _logger.info(f"ℹ️ Sale order already in {sale_order.state} state")


        except Exception as confirm_error:
            _logger.exception(f"❌ Failed to process accepted order: {str(confirm_error)}")
            raise

        # Update order log with success
        _logger.info("📝 Step 2: Updating order log with success status")
        try:
            order_log.sudo().write({
                'status': 'success',
                'remarks': (order_log.remarks or '') + f" | Order accepted and confirmed at {fields.Datetime.now()}"
            })
            _logger.info(f"✅ Order log updated successfully - Log ID: {order_log.id}")
        except Exception as log_error:
            _logger.exception(f"❌ Failed to update order log: {str(log_error)}")

        _logger.info(f"🎉 ========== ORDER ACCEPTED AND CONFIRMED SUCCESSFULLY ==========")
        _logger.info(f"📊 Summary - Order: {sale_order.name}, Customer: {sale_order.partner_id.name}, Total: {sale_order.amount_total}, State: {sale_order.state}")
        
        return sale_order


    def _process_payment(self, admin_env, sale_order, order_log, company):
        """Process payment for the order (used when Delivered)"""
        try:
            _logger.info("💰 Processing payment on Delivery")
            
            if sale_order.order_type != 'PICK-UP':
                invoice = sale_order.invoice_ids.filtered(lambda inv: inv.state != 'cancel')
                if invoice:
                    invoice = invoice[0]
                    _logger.info(f"🔍 Invoice found - ID: {invoice.id}, State: {invoice.state}")

                    if invoice.state != 'posted':
                        _logger.info("📤 Posting invoice")
                        invoice.sudo().action_post()
                        _logger.info("✅ Invoice posted successfully")

                    company_id = invoice.company_id.id
                    payment_method = self._get_blink_payment_method_for_journal(sale_order, order_log)
                    payment_method_line_name = 'Cash' if payment_method == 'Cash' else 'Bank'
                    _logger.info(f"🔍 Processing payment method: {payment_method}")

                    journal = self._get_payment_journal_by_blink_method(admin_env, company, payment_method, company_id)
                    if not journal:
                        expected_journal = 'Cash' if payment_method == 'Cash' else 'Bank'
                        _logger.error(f"❌ Journal named {expected_journal} not found for company {company_id}")
                        raise UserError(f"Journal named {expected_journal} not found")

                    _logger.info(f"✅ Journal found - ID: {journal.id}, Name: {journal.name}")

                    payment_method_line = admin_env['account.payment.method.line'].sudo().with_company(company).search([
                        ('journal_id', '=', journal.id),
                        ('name', '=', payment_method_line_name)
                    ], limit=1)

                    if not payment_method_line:
                        _logger.info(f"🆕 Creating new payment method line: {payment_method_line_name}")
                        payment_method_rec = admin_env['account.payment.method'].sudo().with_company(company).search([
                            ('code', '=', 'manual')
                        ], limit=1)
                        
                        if not payment_method_rec:
                            _logger.error("❌ Manual payment method not found")
                            raise UserError("Manual payment method not found")

                        payment_method_line = admin_env['account.payment.method.line'].sudo().with_company(company).create({
                            'journal_id': journal.id,
                            'name': payment_method_line_name,
                            'payment_method_id': payment_method_rec.id,
                            'payment_type': 'inbound',
                        })
                        _logger.info(f"✅ Payment method line created - ID: {payment_method_line.id}")

                    _logger.info("🔄 Creating payment register")
                    payment_register = admin_env['account.payment.register'].sudo().with_company(company).with_context(
                        active_model='account.move',
                        active_ids=invoice.ids,
                        company_id=company_id
                    ).create({
                        'journal_id': journal.id,
                        'payment_method_line_id': payment_method_line.id,
                        'amount': invoice.amount_residual,
                    })

                    _logger.info("💳 Executing payment creation")
                    payment_register.action_create_payments()
                    _logger.info("✅ Payment created successfully")

                    payments = admin_env['account.payment'].sudo().with_company(company).search([
                        ('invoice_ids', 'in', invoice.ids),
                        ('journal_id', '=', journal.id),
                    ], limit=1)

                    if payments:
                        payments.sudo().write({
                            'sales_channel_id': sale_order.sales_channel_id.id
                        })
                        _logger.info(f"✅ Payment updated with sales channel - Payment ID: {payments.id}")
                else:
                    _logger.warning("⚠️ No invoice found for payment processing")
            else:
                _logger.info("ℹ️ Order type is PICK-UP - Skipping payment creation (manual handling)")

        except Exception as payment_error:
            _logger.exception(f"❌ Payment processing failed: {str(payment_error)}")
            order_log.sudo().write({
                'remarks': (order_log.remarks or '') + f" | Payment creation failed: {str(payment_error)}"
            })

    def _get_blink_payment_method_for_journal(self, sale_order, order_log):
        payment_method = sale_order.payment_method or 'Cash'

        if order_log and order_log.response:
            try:
                response_data = json.loads(order_log.response)
                payment_method = response_data.get('payment_method') or payment_method
            except Exception:
                _logger.exception("Failed to read Blink payment method from order log response")

        return 'Cash' if 'cash' in str(payment_method).lower() else 'Bank'

    def _get_payment_journal_by_blink_method(self, admin_env, company, payment_method, company_id):
        journal_name = 'Cash' if payment_method == 'Cash' else 'Bank'
        journal_type = 'cash' if payment_method == 'Cash' else 'bank'
        _logger.info("🔍 Searching %s journal by name for Blink payment", journal_name)

        journal_model = admin_env['account.journal'].sudo().with_company(company)
        journal = journal_model.search([
            ('company_id', '=', company_id),
            ('name', '=ilike', journal_name),
        ], limit=1)

        if not journal:
            _logger.warning("⚠️ No journal named %s found, trying matching %s journal containing the name", journal_name, journal_type)
            journal = journal_model.search([
                ('company_id', '=', company_id),
                ('type', '=', journal_type),
                ('name', 'ilike', journal_name),
            ], limit=1)

        return journal

    def _return_deliveries(self, env, sale_order):
        validated_pickings = sale_order.picking_ids.filtered(lambda p: p.state == 'done')
        if not validated_pickings:
            return

        location_return_id = env['stock.location']._get_raw_waste_location(sale_order.company_id).id

        for picking in validated_pickings:
            try:
                _logger.info(f"Creating return for picking {picking.name}")

                # 1. Prepare return lines
                return_moves = []
                for move in picking.move_ids:
                    if move.state == 'done' and move.product_uom_qty > 0:
                        return_moves.append((0, 0, {
                            'product_id': move.product_id.id,
                            'quantity': move.product_uom_qty,
                            'move_id': move.id,
                            'uom_id': move.product_id.uom_id.id,
                        }))

                if not return_moves:
                    _logger.warning(f"No returnable moves for picking {picking.name}")
                    continue

                # 2. Create return wizard
                return_wizard = env['stock.return.picking'].with_context(active_id=picking.id, active_ids=picking.ids).create({
                    'picking_id': picking.id,
                    'product_return_moves': return_moves,
                })

                # 3. Execute return (version-safe)
                if hasattr(return_wizard, 'create_returns'):
                    res = return_wizard.create_returns()
                    return_picking_id = res.get('res_id')
                elif hasattr(return_wizard, 'action_create_returns'):
                    res = return_wizard.action_create_returns()
                    return_picking_id = res.get('res_id')
                else:
                    new_picking, _ = return_wizard._create_returns()
                    return_picking_id = new_picking.id

                if not return_picking_id: 
                    _logger.error("Return picking not created")
                    continue

                return_picking = env['stock.picking'].browse(return_picking_id)

                # 4. Force destination location on moves
                return_picking.with_context(force_location=True).write({
                    'location_dest_id': location_return_id,
                })
                return_picking.move_ids.with_context(force_location=True).write({
                    'location_dest_id': location_return_id,
                })

                # 5. Assign & validate return picking
                return_picking.action_assign()
                return_picking.button_validate()

                _logger.info(f"✅ Return picking {return_picking.name} validated with destination {location_return_id}")

            except Exception:
                _logger.exception(f"❌ Failed to return picking {picking.id}")


class BlinkGenericStatusWebhookController(http.Controller):

    def _admin_env(self):
        admin_user = request.env.ref('base.user_admin')
        return request.env(user=admin_user.id)

    def _parse_payload(self):
        raw_data = request.httprequest.data.decode('utf-8')
        return json.loads(raw_data or '{}')

    def _find_sale_order(self, env, order_log, blink_order_id):
        sale_order = env['sale.order'].sudo().browse()
        if order_log and order_log.order_id:
            try:
                sale_order = env['sale.order'].sudo().browse(int(order_log.order_id)).exists()
            except (TypeError, ValueError):
                sale_order = env['sale.order'].sudo().browse()
        if not sale_order and order_log and order_log.order_name:
            sale_order = env['sale.order'].sudo().search([('name', '=', order_log.order_name)], limit=1)
        if not sale_order:
            sale_order = env['sale.order'].sudo().search([('blink_order_id', '=', blink_order_id)], limit=1)
        return sale_order

    @http.route('/blink-status', type='jsonrpc', auth='public', csrf=False, methods=['POST'])
    def blink_status_update(self, **kwargs):
        """Receive a Blink status webhook and update the generic Odoo order flow."""
        with blink_order_log_capture(request.env):
            return self._blink_status_update_with_persistent_logs(**kwargs)

    def _blink_status_update_with_persistent_logs(self, **kwargs):
        _logger.info("Blink status webhook received.")
        admin_env = self._admin_env()
        service = admin_env['blink.tracker'].sudo()

        try:
            data = self._parse_payload()
            if not data:
                return {"status": "error", "message": "No JSON payload received"}

            blink_order_id = service._blink_order_id(data)
            status_code = service._blink_status_code(data.get('status'))
            if not blink_order_id:
                return {"status": "error", "message": "Missing Blink order ID"}

            order_log = admin_env['blink.order.log'].sudo().search([('blink_id', '=', blink_order_id)], limit=1)
            if order_log:
                bind_blink_order_log(order_log)
            sale_order = self._find_sale_order(admin_env, order_log, blink_order_id)

            if status_code == 1 and not sale_order:
                if not order_log or not order_log.response:
                    return {"status": "error", "message": "Order payload was not found in Blink logs"}
                order_data = json.loads(order_log.response)
                tracker = order_log.tracker_id or service._get_or_create_tracker()
                sale_order, missing_products, sales_channel = service._create_sale_order_from_blink(
                    order_data,
                    tracker=tracker,
                    company=admin_env.company,
                    confirm=service._should_confirm_sale_order('accepted'),
                )
                if not sale_order:
                    service._update_order_log(
                        order_log,
                        'failed',
                        'Accepted status received, but products were not found: %s' % ', '.join(missing_products),
                    )
                    return {"status": "error", "message": "Products not found in Odoo", "missing_products": missing_products}

                service._update_order_log(order_log, 'success', 'Sale Order created from accepted status.', **{
                    'order_id': str(sale_order.id),
                    'order_name': sale_order.name,
                    'payment_method': sale_order.payment_method,
                    'sales_channel_id': sales_channel.id if sales_channel else False,
                    'order_type': sale_order.order_type,
                })
                service._run_document_automation(sale_order, 'accepted')

            elif status_code == 1 and sale_order:
                if service._should_confirm_sale_order('accepted') and sale_order.state not in ('sale', 'done'):
                    sale_order.action_confirm()
                sale_order.write({'blink_order_status': '1'})
                service._run_document_automation(sale_order, 'accepted')
                if order_log:
                    service._update_order_log(order_log, 'success', 'Order accepted by Blink.', **{
                        'order_id': str(sale_order.id),
                        'order_name': sale_order.name,
                    })

            elif status_code == 6:
                if sale_order:
                    sale_order.write({'blink_order_status': '6'})
                if order_log:
                    service._update_order_log(order_log, 'ready', 'Order marked ready by Blink.')

            elif status_code == 2:
                automation = service._run_document_automation(sale_order, 'dispatched') if sale_order else {}
                if sale_order:
                    sale_order.write({'blink_order_status': '2'})
                if order_log:
                    remarks = 'Order dispatched by Blink.'
                    if sale_order:
                        if service._delivery_validation_timing() == 'dispatched':
                            remarks += ' Delivery validated.' if automation.get('delivery_validated') else ' Delivery validation skipped or failed.'
                    service._update_order_log(order_log, 'dispatched', remarks)

            elif status_code == 3:
                if sale_order:
                    sale_order.write({'blink_order_status': '3'})
                    service._run_document_automation(sale_order, 'delivered')
                if order_log:
                    service._update_order_log(order_log, 'delivered', 'Order delivered by Blink.')

            elif status_code == 4:
                if sale_order:
                    service._return_deliveries(sale_order)
                    if sale_order.state != 'cancel':
                        sale_order.action_cancel()
                    sale_order.write({'blink_order_status': '4'})
                if order_log:
                    service._update_order_log(order_log, 'cancelled', 'Order cancelled by Blink.')

            else:
                if order_log:
                    service._update_order_log(order_log, 'partial', 'Unhandled Blink status: %s' % data.get('status'))

            return {
                "status": "success",
                "message": "Status processed",
                "order_id": sale_order.id if sale_order else False,
                "order_name": sale_order.name if sale_order else False,
            }

        except Exception as error:
            _logger.exception("Blink status webhook failed.")
            return {
                "status": "error",
                "message": str(error),
                "error_type": type(error).__name__,
            }
