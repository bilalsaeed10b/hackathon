from odoo import http, fields
from odoo.http import request
from odoo.tools.float_utils import float_compare
from datetime import timedelta
from odoo.exceptions import UserError
import json
import logging
import requests

from odoo.addons.blink_integration.models.blink_process_logging import (
    bind_blink_order_log,
    blink_order_log_capture,
)

_logger = logging.getLogger(__name__)

class BlinkCoIntegrationController(http.Controller):

    def _get_or_create_webhook_tracker(self, admin_env, company=False):
        tracker_model = admin_env['blink.tracker'].sudo()
        if company:
            tracker_model = tracker_model.with_company(company)

        today = fields.Date.today()
        tracker = tracker_model.search([
            ('created_date', '>=', fields.Datetime.to_string(fields.Datetime.from_string(today))),
            ('created_date', '<', fields.Datetime.to_string(fields.Datetime.from_string(today) + timedelta(days=1))),
        ], limit=1)

        if tracker:
            return tracker

        return tracker_model.create({
            'url': 'https://api.blinkco.io/',
            'username': 'OPTP_Testing_APIUser',
            'password': '123',
        })

    def _create_webhook_order_log(self, admin_env, tracker, data, branch_id, company=False, remarks='Processing started'):
        order_log_model = admin_env['blink.order.log'].sudo()
        if company:
            order_log_model = order_log_model.with_company(company)

        order_log = order_log_model.create({
            'tracker_id': tracker.id if tracker else False,
            'response': json.dumps(data),
            'blink_id': data.get('blink_order_id'),
            'branch_id': str(branch_id or ''),
            'status': 'failed',
            'remarks': remarks,
            'fetched_type': 'webhook',
        })
        bind_blink_order_log(order_log)
        request.env.cr.commit()
        return order_log

    def _update_webhook_order_log(self, order_log, status, remarks, company=False, **values):
        if not order_log or not order_log.exists():
            return

        order_log = order_log.sudo()
        bind_blink_order_log(order_log)
        if company:
            order_log = order_log.with_company(company)

        values.update({
            'status': status,
            'remarks': remarks,
        })
        order_log.write(values)
        request.env.cr.commit()

    def _complete_foodpanda_order(self, admin_env, sale_order, order_log, company):
        """Post and pay the Foodpanda invoice as part of the new-order webhook."""
        _logger.info("🧾 Completing Foodpanda order immediately: %s", sale_order.name)

        try:
            invoice = sale_order.invoice_ids.filtered(lambda inv: inv.state != 'cancel')[:1]
            if not invoice:
                invoice = sale_order._create_invoices()[:1]
                _logger.info("✅ Foodpanda invoice created: %s", invoice.id)
            else:
                _logger.info("ℹ️ Foodpanda invoice already exists: %s", invoice.id)

            if invoice.state != 'posted':
                invoice.sudo().action_post()
                _logger.info("✅ Foodpanda invoice posted: %s", invoice.id)

            if invoice.payment_state == 'paid' or invoice.amount_residual <= 0:
                _logger.info("ℹ️ Foodpanda invoice already paid: %s", invoice.id)
                return invoice

            journal = self._get_foodpanda_receivable_journal(admin_env, company, invoice.company_id.id)
            if not journal:
                raise UserError("Journal named foodpanda receivable not found")

            payment_method_line = self._get_or_create_foodpanda_payment_method_line(admin_env, company, journal)

            payment_register = admin_env['account.payment.register'].sudo().with_company(company).with_context(
                active_model='account.move',
                active_ids=invoice.ids,
                company_id=invoice.company_id.id,
            ).create({
                'journal_id': journal.id,
                'payment_method_line_id': payment_method_line.id,
                'amount': invoice.amount_residual,
            })
            payment_register.action_create_payments()

            _logger.info("✅ Foodpanda invoice paid via journal %s", journal.name)
            order_log.sudo().with_company(company).write({
                'remarks': (order_log.remarks or '') + ' | Foodpanda invoice created, posted, and paid'
            })
            return invoice

        except Exception as error:
            _logger.exception("❌ Failed to complete Foodpanda order %s", sale_order.name)
            order_log.sudo().with_company(company).write({
                'remarks': (order_log.remarks or '') + f" | Foodpanda completion failed: {str(error)}"
            })
            raise

    def _get_foodpanda_receivable_journal(self, admin_env, company, company_id):
        journal_model = admin_env['account.journal'].sudo().with_company(company)
        journal_names = ('foodpanda receivable', 'foodpanda recieveable')
        company_ids = []
        invoice_company = admin_env['res.company'].sudo().browse(company_id)

        while invoice_company:
            company_ids.append(invoice_company.id)
            invoice_company = invoice_company.parent_id

        for target_company_id in company_ids:
            for journal_name in journal_names:
                journal = journal_model.search([
                    ('company_id', '=', target_company_id),
                    ('name', '=ilike', journal_name),
                ], limit=1)
                if journal:
                    if target_company_id != company_id:
                        _logger.warning(
                            "Foodpanda receivable journal %s belongs to parent company %s, not invoice company ID %s",
                            journal.name,
                            journal.company_id.display_name,
                            company_id,
                        )
                    return journal

            journal = journal_model.search([
                ('company_id', '=', target_company_id),
                ('name', 'ilike', 'foodpanda receivable'),
            ], limit=1)
            if journal:
                if target_company_id != company_id:
                    _logger.warning(
                        "Foodpanda receivable journal %s belongs to parent company %s, not invoice company ID %s",
                        journal.name,
                        journal.company_id.display_name,
                        company_id,
                    )
                return journal

        return journal_model.browse()

    def _get_or_create_foodpanda_payment_method_line(self, admin_env, company, journal):
        payment_method_line = admin_env['account.payment.method.line'].sudo().with_company(company).search([
            ('journal_id', '=', journal.id),
            ('payment_type', '=', 'inbound'),
        ], limit=1)

        if payment_method_line:
            return payment_method_line

        payment_method = admin_env['account.payment.method'].sudo().with_company(company).search([
            ('code', '=', 'manual')
        ], limit=1)
        if not payment_method:
            raise UserError("Manual payment method not found")

        return admin_env['account.payment.method.line'].sudo().with_company(company).create({
            'journal_id': journal.id,
            'name': 'Foodpanda Receivable',
            'payment_method_id': payment_method.id,
            'payment_type': 'inbound',
        })

    # Legacy project-specific route disabled. Generic /new-orders route is defined below.
    # @http.route('/new-orders', type='jsonrpc', auth='public', csrf=False, methods=['POST'])
    def new_order(self, **kwargs):
        """Receive Blink order webhook and log it in blink.order.log for company ID 2"""
        with blink_order_log_capture(request.env):
            return self._new_order_with_persistent_logs(**kwargs)

    def _new_order_with_persistent_logs(self, **kwargs):
        _logger.info("🚀 ========== BLINK ORDER WEBHOOK STARTED ==========")
        admin_env = False
        company = False
        tracker = False
        order_log = False
        
        try:

            _logger.info("📥 Step 2: Parsing JSON payload")
            raw_data = request.httprequest.data.decode('utf-8')
            _logger.info(f"📄 Raw JSON payload: {raw_data}")

            data = json.loads(raw_data)
            if not data:
                _logger.warning("⚠️ Empty JSON payload received")
                return {"status": "error", "message": "No JSON payload received"}

            _logger.info(f"📦 Blink Order Data Received - Order ID: {data.get('blink_order_id', 'Unknown')}, Key: {data.get('order_key', 'Unknown')}")
            _logger.info(f"🔍 Full order data: {json.dumps(data, indent=2)}")

            admin_user = request.env.ref('base.user_admin').id
            admin_env = request.env(user=admin_user)

            branch_id = data.get('blink_branch_id')
            _logger.info(f"🔍 branch_id: {branch_id}")

            tracker = self._get_or_create_webhook_tracker(admin_env)
            order_log = self._create_webhook_order_log(
                admin_env,
                tracker,
                data,
                branch_id,
                remarks='Processing started: resolving Blink branch/company',
            )

            if not branch_id:
                self._update_webhook_order_log(
                    order_log,
                    'failed',
                    'Missing blink_branch_id in webhook payload. Cannot map order to an Odoo company.',
                    blink_id=data.get('blink_order_id', ''),
                )
                return {"status": "error", "message": "Branch ID not provided"}

            company = admin_env['res.company'].sudo().search([('company_registry', '=', str(branch_id))], limit=1)
            _logger.info(f"🔍 company: {company}")
            if not company:
                self._update_webhook_order_log(
                    order_log,
                    'failed',
                    f"Company not found for Blink branch {branch_id}. Verify Company Registry matches blink_branch_id.",
                    blink_id=data.get('blink_order_id', ''),
                    branch_id=str(branch_id),
                )
                return {"status": "error", "message": "Company not found for this branch"}

            _logger.info(f"✅ Company found: {company.name} (ID: {company.id})")

            is_foodpanda = 'FOODPANDA' in str(data.get('channel', '')).upper()


            # ------------------------
            # 2️⃣ Create Tracker
            # ------------------------
            _logger.info("🔄 Step 3: Creating Blink Tracker")
            try:
                _logger.info("🔄 Step 3: Creating or getting today's Blink Tracker")

                tracker = self._get_or_create_webhook_tracker(admin_env, company)
                _logger.info(f"✅ Using webhook tracker for today - ID: {tracker.id}")

            except Exception as tracker_error:
                _logger.exception(f"❌ Failed to create tracker: {str(tracker_error)}")
                self._update_webhook_order_log(
                    order_log,
                    'failed',
                    f"Tracker setup failed: {str(tracker_error)}",
                    company=company,
                )
                raise

            # ------------------------
            # 1️⃣ Create Log
            # ------------------------
            _logger.info("📝 Step 4: Creating Order Log entry")
            try:
                order_log.sudo().with_company(company).write({
                    'tracker_id': tracker.id,
                    'blink_id': data.get('blink_order_id'),
                    'branch_id': str(data.get('blink_branch_id') or ''),
                    'status': 'failed',
                    'remarks': 'Processing started: company resolved; processing customer and products',
                    'fetched_type': 'webhook',
                })
                request.env.cr.commit()
                _logger.info(f"✅ Order Log created - ID: {order_log.id}")
            except Exception as log_error:
                _logger.exception(f"❌ Failed to create order log: {str(log_error)}")
                raise

            # ------------------------
            # 3️⃣ Create / Get Customer
            # ------------------------
            _logger.info("👤 Step 5: Processing customer information")
            try:
                customer_name = data.get('customer_name', 'Unknown Customer')
                customer_phone = data.get('customer_phone', '')
                customer_address = data.get('customer_address_description', '')
                
                _logger.info(f"🔍 Customer details - Name: {customer_name}, Phone: {customer_phone}")

                # Check if customer already exists for this tracker
                blink_customer = request.env['blink.customer'].sudo().with_company(company).search([
                    ('tracker_id', '=', tracker.id),
                    ('name', '=', customer_name),
                    ('contact', '=', customer_phone),
                ], limit=1)

                if blink_customer:
                    _logger.info(f"✅ Existing Blink Customer found - ID: {blink_customer.id}")
                else:
                    blink_customer = request.env['blink.customer'].sudo().with_company(company).create({
                        'tracker_id': tracker.id,
                        'name': customer_name,
                        'contact': customer_phone,
                        'address': customer_address,
                    })
                    _logger.info(f"✅ New Blink Customer created - ID: {blink_customer.id}")

                if is_foodpanda:
                    _logger.info("FOODPANDA order detected - using Foodpanda as sale order customer")
                    partner = request.env['res.partner'].sudo().with_company(company).search([
                        ('name', '=', 'Foodpanda'),
                        '|', ('company_id', '=', False), ('company_id', '=', company.id)
                    ], order='company_id desc', limit=1)
                    if partner:
                        _logger.info(f"✅ Existing Foodpanda partner found - ID: {partner.id}")
                    else:
                        partner = request.env['res.partner'].sudo().with_company(company).create({
                            'name': 'Foodpanda',
                            'company_id': company.id,
                        })
                        _logger.info(f"✅ New Foodpanda partner created - ID: {partner.id}")
                else:
                    # Search for existing partner
                    _logger.info(f"🔍 Searching for existing partner: {customer_name}")
                    partner = request.env['res.partner'].sudo().with_company(company).search([
                        ('name', '=', customer_name)
                    ], limit=1)
                    
                    if partner:
                        _logger.info(f"✅ Existing partner found - ID: {partner.id}")
                    else:
                        _logger.info("🆕 Creating new partner")
                        partner = request.env['res.partner'].sudo().with_company(company).create({
                            'name': customer_name,
                            'phone': customer_phone,
                            'email': data.get('customer_email', ''),
                            'street': customer_address,
                            'city': data.get('area_name', ''),
                            'company_id': company.id,
                        })
                        _logger.info(f"✅ New partner created - ID: {partner.id}")

            except Exception as customer_error:
                _logger.exception(f"❌ Customer processing failed: {str(customer_error)}")
                self._update_webhook_order_log(
                    order_log,
                    'failed',
                    f"Customer processing failed: {str(customer_error)}",
                    company=company,
                )
                raise

            # ------------------------
            # 4️⃣ Create / Get Sales Channel
            # ------------------------
            _logger.info("🛍️ Step 6: Processing sales channel")
            try:
                channel_name = data.get('channel', '')
                _logger.info(f"🔍 Sales channel: {channel_name}")
                
                sales_channel = request.env['blink.sales.channel'].sudo().with_company(company).search([
                    ('name', '=', channel_name)
                ], limit=1)
                
                if sales_channel:
                    _logger.info(f"✅ Existing sales channel found - ID: {sales_channel.id}")
                else:
                    _logger.info("🆕 Creating new sales channel")
                    sales_channel = request.env['blink.sales.channel'].sudo().with_company(company).create({
                        'name': channel_name
                    })
                    _logger.info(f"✅ New sales channel created - ID: {sales_channel.id}")

            except Exception as channel_error:
                _logger.exception(f"❌ Sales channel processing failed: {str(channel_error)}")
                self._update_webhook_order_log(
                    order_log,
                    'failed',
                    f"Sales channel processing failed: {str(channel_error)}",
                    company=company,
                )
                raise

            # ------------------------
            # 5️⃣ Search Products Only
            # ------------------------
            _logger.info("📦 Step 7: Processing product lines")
            product_lines = data.get('products', [])
            _logger.info(f"🔍 Found {len(product_lines)} product(s) in order")
            
            odoo_order_lines = []
            missing_products = []

            for index, prod in enumerate(product_lines):
                product_name = prod.get('name', 'Unknown Product').strip()
                blink_product_id = prod.get('blink_product_id', '')
                quantity = float(prod.get('quantity', 1))
                
                # Use item_price as base price and unit_price as fallback
                item_price = float(prod.get('item_price', prod.get('unit_price', 0.0)))
                unit_price = float(prod.get('unit_price', 0.0))
                total_price = quantity * unit_price
                
                _logger.info(f"🔍 Processing product {index + 1}: {product_name}, Qty: {quantity}, Price: {item_price}")

                try:
                    # Bilal Saeed 
                    blink_product_id_var = str(prod.get('product_id', '')).strip()
                    blink_product = request.env['blink.product'].sudo().with_company(company).search([
                        ('tracker_id', '=', tracker.id),
                        ('blink_product_id', '=', blink_product_id_var),
                    ], limit=1)
                    # Bilal Saeed 


                    if not blink_product:
                        blink_product = request.env['blink.product'].sudo().with_company(company).create({
                            'tracker_id': tracker.id,
                            'name': product_name,
                            'blink_product_id': blink_product_id,
                            'quantity': quantity,
                            'unit_price': unit_price,
                            'total_price': total_price,
                        })

                    
                    # Bilal Saeed 
                    blink_product_id_var = str(prod.get('product_id', '')).strip()
                    odoo_product = False
                    
                    if blink_product_id_var:
                        # Bilal Saeed Product searching strictly by default_code
                        odoo_product = request.env['product.product'].sudo().search([
                            ('default_code', '=', blink_product_id_var)
                        ], order='id desc', limit=1)
                        
                        if odoo_product:
                            # Bilal Saeed: Fix for bi_product_secondary_uom crash
                            # If secondary_uom is enabled but no UOM is set, it crashes during SO creation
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
                    
                    if odoo_product:
                        _logger.info(f"✅ Product found - Odoo Product ID: {odoo_product.id}")
                        # Add main product line
                        odoo_order_lines.append((0, 0, {
                            'product_id': odoo_product.id,
                            'product_uom_qty': quantity,
                            'qty_delivered': quantity,
                            'price_unit': item_price,
                            'product_uom': odoo_product.uom_id.id,
                            'name': product_name,
                        }))
                    # Bilal Saeed 


                    # Process Options (Modifiers/Children)
                    for opt in prod.get('options', []):
                        opt_name = opt.get('name', '').strip()
                        opt_qty = float(opt.get('quantity', 1))
                        opt_price = float(opt.get('unit_price', 0.0))
                        
                        # Bilal Saeed
                        # Skip if it's just a repetition of the parent name with 0 price AND no ID
                        if opt_name == product_name and opt_price == 0 and not opt.get('modifier_option_id'):
                            continue
                        # Bilal Saeed
                            
                        if not opt_name:
                            continue

                        # Bilal Saeed 
                        blink_opt_id_var = str(opt.get('modifier_option_id', '')).strip()
                        odoo_opt_product = False
                        
                        if blink_opt_id_var:
                            # Bilal Saeed Option searching strictly by default_code
                            odoo_opt_product = request.env['product.product'].sudo().search([
                                ('default_code', '=', blink_opt_id_var)
                            ], order='id desc', limit=1)
                            
                            if odoo_opt_product:
                                # Bilal Saeed: Fix for bi_product_secondary_uom crash
                                if hasattr(odoo_opt_product, 'secondary_uom') and odoo_opt_product.secondary_uom and not odoo_opt_product.secondary_uom_id:
                                    _logger.info(f"🔧 Fixing inconsistent secondary UOM for option: {odoo_opt_product.display_name}")
                                    odoo_opt_product.sudo().write({'secondary_uom': False})
                                
                                if not odoo_opt_product.uom_id:
                                    _logger.error(f"❌ Option found but missing UOM: {odoo_opt_product.display_name}")
                                    odoo_opt_product = False
                            # Bilal Saeed

                            if not odoo_opt_product:
                                _logger.error(f"❌ Option product missing in Odoo: {opt_name}")
                                missing_products.append(opt_name)
                                continue

                        if odoo_opt_product:
                            odoo_order_lines.append((0, 0, {
                                'product_id': odoo_opt_product.id,
                                'product_uom_qty': opt_qty * quantity,
                                'qty_delivered': opt_qty * quantity,
                                'price_unit': opt_price,
                                'product_uom': odoo_opt_product.uom_id.id,
                                'name': opt_name,
                            }))
                        # Bilal Saeed 

                except Exception as product_error:
                    _logger.exception(f"❌ Error processing product {product_name}: {str(product_error)}")
                    missing_products.append(product_name)

            # Bilal Saeed - Proceed if at least one line is valid
            if not odoo_order_lines:
                _logger.warning(f"🚨 No products matched in Odoo: {missing_products}")
                self._update_webhook_order_log(
                    order_log,
                    'failed',
                    f"No products found in Odoo matching IDs: {', '.join(missing_products) if missing_products else 'None'}",
                    company=company,
                )
                return {"status": "error", "message": "Products not found in system"}

            if missing_products:
                _logger.warning(f"⚠️ Some products were missing and skipped: {missing_products}")

            _logger.info(f"✅ All {len(odoo_order_lines)} product(s) processed successfully")

            # 35454 Muhammad Ashhad Jamal exception replicated
            delivery_charges = float(data.get('delivery_charges', 0.0))
            if delivery_charges > 0:
                _logger.info(f"🚚 Adding delivery charges line: {delivery_charges}")
                delivery_product = request.env['product.product'].sudo().search([
                    ('name', '=', 'blink delivery charges')
                ], limit=1)

                if not delivery_product:
                    _logger.warning("⚠️ Product 'blink delivery charges' not found in Odoo")
                else:
                    odoo_order_lines.append((0, 0, {
                        'product_id': delivery_product.id,
                        'product_uom_qty': 1,
                        'qty_delivered': 1,
                        'price_unit': delivery_charges,
                        'product_uom': delivery_product.uom_id.id,
                        'name': delivery_product.name,
                    }))
            # End 35454 replication
            
            # Bilal Saeed
            # 🎁 Add Promo Code Discount
            promo_code = data.get('promo_code')
            promo_discount = float(data.get('promo_discount', 0.0))
            if promo_code and promo_discount > 0:
                _logger.info(f"🎁 Adding promo discount: {promo_code} ({promo_discount})")
                promo_product = request.env['product.product'].sudo().with_company(company).search([
                    ('name', '=', promo_code),
                    '|', ('company_id', '=', False), ('company_id', '=', company.id)
                ], limit=1)
                
                if not promo_product:
                    _logger.info(f"🆕 Creating promo product: {promo_code}")
                    # Get default UOM for service products
                    uom_unit = request.env.ref('uom.product_uom_unit', raise_if_not_found=False)
                    
                    promo_product = request.env['product.product'].sudo().with_company(company).create({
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
            # Bilal Saeed

            # ------------------------
            # 6️⃣ Create Sale Order (only if all products found AND status is Accepted)
            # ------------------------
            _logger.info("🛒 Step 8: Creating Sale Order")
            blink_status = int(data.get('status', 0))  # Default to 0 (Pending) if missing
            
            if is_foodpanda:
                blink_status = 1
            # Bilal Saeed
            
            payment_method_raw = data.get('payment_method', '')
            payment_method = 'Card' if 'Card' in payment_method_raw else 'Cash' if 'Cash' in payment_method_raw else 'Bank' if 'Bank' in payment_method_raw else 'Online' if 'Online' in payment_method_raw else 'Cash'

            if blink_status == 1:
                try:
                    blink_order_id = data.get('blink_order_id')
                    order_key = data.get('order_key')
                    order_type = data.get('type', '')
                    total_price = float(data.get('total_price', 0.0))
                    
                    _logger.info(f"🔍 Order details - Blink ID: {blink_order_id}, Key: {order_key}, Total: {total_price}, Type: {order_type}")

                    # Bilal Saeed 35402 Fiscal Position (replicated from webhook)
                    fiscal_position = request.env['account.fiscal.position'].sudo().search([
                        ('taxation_dept', '=', company.taxation_dept),
                        ('payment_method', '=', payment_method)
                    ], limit=1)
                    if fiscal_position:
                        _logger.info(f"✅ Matching Fiscal Position found: {fiscal_position.name}")
                    else:
                        _logger.warning(f"⚠️ No matching Fiscal Position found for dept: {company.taxation_dept} and payment: {payment_method}")
                    # Bilal Saeed 35402

                    # Bilal Saeed - Map payment method to Cash/Bank for journal assignment
                    blink_payment_method = data.get('payment_method', '')
                    mapped_payment_method = 'Cash'
                    if blink_payment_method:
                        payment_lower = blink_payment_method.lower()
                        if 'cash' in payment_lower:
                            mapped_payment_method = 'Cash'
                        elif 'bank' in payment_lower or 'transfer' in payment_lower:
                            mapped_payment_method = 'Bank'
                        elif 'card' in payment_lower or 'online' in payment_lower:
                            mapped_payment_method = 'Cash'
                        else:
                            mapped_payment_method = 'Cash'
                    _logger.info(f"🔍 Mapped payment method '{blink_payment_method}' to '{mapped_payment_method}'")
                    # Bilal Saeed

                    # Bilal Saeed exception for pricelist Fix
                    pricelist = request.env['product.pricelist'].sudo().search([
                        ('name', '=', 'Blink Orders'),
                        '|', ('company_id', '=', False), ('company_id', '=', company.id)
                    ], order='company_id desc', limit=1)
                    
                    if not pricelist:
                        pricelist = request.env['product.pricelist'].sudo().with_company(company).with_context(no_sync=True).create({
                            'name': 'Blink Orders',
                            'company_id': company.id,
                        })
                        _logger.info(f"'Blink Orders' pricelist created on {company.name}.")
                    # Bilal Saeed

                    sale_order_data = {
                        'partner_id': partner.id,
                        'company_id': company.id,
                        'foodpanda_customer_name': customer_name if is_foodpanda else False,
                        'blink_order_id': blink_order_id,
                        'note': f"Blink Order: {order_key} | Payment: {payment_method_raw}",
                        'amount_total': total_price,
                        'fiscal_position_id': fiscal_position.id if fiscal_position else False,
                        'order_line': odoo_order_lines,
                        'sales_channel_id': sales_channel.id,
                        'is_blink_order': True,
                        'payment_method': mapped_payment_method,
                        'order_type': order_type,
                        'blink_order_status': str(blink_status),
                        'blink_order_key': order_key,
                        'pricelist_id': pricelist.id or False,
                    }
                    _logger.debug(f"📋 Sale Order data: {sale_order_data}")

                    sale_order = request.env['sale.order'].sudo().with_company(company).create(sale_order_data)
                    # talha 33082 Fix
                    sale_order.name = "Blink_" + sale_order.name
                    
                    _logger.info(f"✅ Sale Order created - ID: {sale_order.id}, Name: {sale_order.name}")
                    
                    # Confirm the order if it is created (since status is 1)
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
                        
                        # Bilal Saeed 36965
                        for picking in sale_order.picking_ids:
                            if picking.state not in ('done', 'cancel'):
                                picking.action_assign()
                                for move in picking.move_ids_without_package:
                                    if float_compare(
                                        move.quantity,
                                        move.product_uom_qty,
                                        precision_rounding=move.product_uom.rounding,
                                    ) != 0:
                                        move.quantity = move.product_uom_qty
                                res = picking.with_context(skip_immediate=True, skip_backorder=True, skip_sms=True).button_validate()
                                if isinstance(res, dict) and res.get('res_model'):
                                    _logger.warning("button_validate returned an action %s, attempting to process wizard", res.get('res_model'))
                                    wizard = request.env[res['res_model']].with_company(company).with_context(res.get('context', {})).create({})
                                    if hasattr(wizard, 'process'):
                                        wizard.process()
                                    elif hasattr(wizard, 'process_cancel_backorder'):
                                        wizard.process_cancel_backorder()
                        # Bilal Saeed 36965

                    _logger.info(f"✅ Sale Order confirmed immediately - State: {sale_order.state}")

                    if is_foodpanda:
                        pending_pickings = sale_order.picking_ids.filtered(lambda picking: picking.state not in ('done', 'cancel'))
                        if pending_pickings:
                            raise UserError(
                                f"Foodpanda delivery validation failed for: {', '.join(pending_pickings.mapped('name'))}"
                            )
                        self._complete_foodpanda_order(admin_env, sale_order, order_log, company)

                    # Bilal Saeed 36965 exception for FOODPANDA
                    log_status = 'success'
                    log_remarks = f"Sale Order Created: {sale_order.name}"

                    if is_foodpanda:
                        _logger.info(f"🚀 FOODPANDA order accepted and completed immediately.")
                        log_remarks += " - Foodpanda order confirmed, delivered, invoiced, and paid immediately"
                    else:
                        log_remarks += " - Awaiting status confirmation from Blink"
                    
                    order_log.sudo().with_company(company).write({
                        'tracker_id': tracker.id,
                        'order_id': sale_order.id,
                        'order_name': sale_order.name,
                        'blink_id': data.get('blink_order_id', ''),
                        'status': log_status,
                        'remarks': log_remarks,
                        'sales_channel_id': sales_channel.id,
                        'payment_method': payment_method,
                        'order_type': data.get('type', ''),
                        'fetched_type': 'webhook',
                    })
                    request.env.cr.commit()
                    _logger.info(f"📝 Log updated with {log_status} status for sale order {sale_order.name}")
                    # Bilal Saeed

                except Exception as order_error:
                    _logger.exception(f"❌ Sale Order creation failed: {str(order_error)}")
                    self._update_webhook_order_log(
                        order_log,
                        'failed',
                        f"Sale Order creation failed: {str(order_error)}",
                        company=company,
                    )
                    raise

            else:
                 # Status is NOT 1 (e.g. 0 Pending)
                _logger.info(f"⏳ Status is {blink_status} (Not Accepted) - Skipping Sale Order creation")
                sale_order = None # No SO created

            # ------------------------
            # 9️⃣ Update Log and Summary
            # ------------------------
            _logger.info("📝 Step 9: Updating order log")
            try:
                if sale_order:
                    # Bilal Saeed 36965 exception for FOODPANDA
                    log_status = 'success' if is_foodpanda else 'partial'
                    if is_foodpanda:
                        log_remarks = (
                            f"Sale Order {sale_order.name} created successfully. "
                            f"Foodpanda customer: {customer_name}. Order confirmed, delivered, invoiced, and paid immediately."
                        )
                    else:
                        log_remarks = f"Sale Order {sale_order.name} created successfully. Awaiting Blink status webhook for confirmation."
                    order_log.sudo().with_company(company).write({
                        'status': log_status,
                        'remarks': log_remarks,
                    })
                    # Bilal Saeed 36965
                else:
                    order_log.sudo().with_company(company).write({
                        'status': 'partial', 
                        'blink_id': data.get('blink_order_id', ''),
                        'sales_channel_id': sales_channel.id,
                        'payment_method': payment_method,
                        'order_type': data.get('type', ''),
                        'remarks': f"Order logged with status {blink_status}. Sale Order creation deferred until Accepted status.",
                    })
                
                request.env.cr.commit()
                _logger.info(f"✅ Order log updated - Log ID: {order_log.id}")
            except Exception as log_update_error:
                _logger.exception(f"❌ Failed to update order log: {str(log_update_error)}")

            _logger.info(f"🎉 ========== BLINK ORDER PROCESSED ==========")
            if sale_order:
                 _logger.info(f"📊 Summary - Order: {sale_order.name}, Customer: {partner.name}, Total: {sale_order.amount_total}")
            
            return {
                "status": "success", 
                "message": "Order processed successfully", 
                "log_id": order_log.id,
                "sale_order_id": sale_order.id if sale_order else False,
                "sale_order_name": sale_order.name if sale_order else "Not Created"
            }

        except Exception as e:
            _logger.exception("🔥 ========== CRITICAL ERROR IN BLINK ORDER WEBHOOK ==========")
            _logger.error(f"💥 Final error catch: {str(e)}")
            _logger.error(f"📋 Error type: {type(e).__name__}")
            
            # Try to update the order log with the final error if it exists
            try:
                if 'order_log' in locals() and order_log.exists():
                    status_to_write = 'partial' if order_log.order_name else 'failed'
                    self._update_webhook_order_log(
                        order_log,
                        status_to_write,
                        f"Critical error: {str(e)}",
                        company=company,
                    )
                    _logger.info("✅ Order log updated with critical error info")
            except Exception as final_error:
                _logger.exception(f"❌ Even failed to update order log with error: {str(final_error)}")
            
            return {
                "status": "error", 
                "message": str(e),
                "error_type": type(e).__name__
            }


class BlinkCoGenericIntegrationController(http.Controller):

    def _admin_env(self):
        admin_user = request.env.ref('base.user_admin')
        return request.env(user=admin_user.id)

    def _parse_payload(self):
        raw_data = request.httprequest.data.decode('utf-8')
        return json.loads(raw_data or '{}')

    @http.route('/new-orders', type='jsonrpc', auth='public', csrf=False, methods=['POST'])
    def new_order(self, **kwargs):
        """Receive a Blink order webhook and create a generic Odoo sale order."""
        with blink_order_log_capture(request.env):
            return self._new_order_with_persistent_logs(**kwargs)

    def _new_order_with_persistent_logs(self, **kwargs):
        _logger.info("Blink new order webhook received.")
        admin_env = self._admin_env()
        service = admin_env['blink.tracker'].sudo()
        tracker = service._get_or_create_tracker()
        order_log = False

        try:
            data = self._parse_payload()
            if not data:
                return {"status": "error", "message": "No JSON payload received"}

            blink_order_id = service._blink_order_id(data)
            order_log = service._create_order_log(
                data,
                tracker=tracker,
                fetched_type='webhook',
                status='failed',
                remarks='Processing started',
            )

            if not blink_order_id:
                service._update_order_log(order_log, 'failed', 'Missing Blink order ID in webhook payload.')
                return {"status": "error", "message": "Missing Blink order ID"}

            existing_order = admin_env['sale.order'].sudo().search([('blink_order_id', '=', blink_order_id)], limit=1)
            if existing_order:
                service._update_order_log(order_log, 'success', 'Sale Order already exists.', **{
                    'order_id': str(existing_order.id),
                    'order_name': existing_order.name,
                    'payment_method': existing_order.payment_method,
                    'sales_channel_id': existing_order.sales_channel_id.id,
                    'order_type': existing_order.order_type,
                })
                return {
                    "status": "success",
                    "message": "Order already exists",
                    "order_id": existing_order.id,
                    "order_name": existing_order.name,
                }

            status_code = service._blink_status_code(data.get('status'))
            if not service._should_create_sale_order(data, 'received'):
                service._update_order_log(
                    order_log,
                    'partial',
                    'Order logged. Sale Order creation is configured for accepted status.',
                    payment_method=service._normalize_payment_method(data.get('payment_method')),
                    order_type=service._normalize_order_type(data.get('type') or data.get('delivery_type')),
                )
                return {"status": "success", "message": "Order logged; awaiting configured creation timing"}

            event = 'accepted' if status_code == 1 and service._sale_order_creation_timing() == 'accepted' else 'received'

            sale_order, missing_products, sales_channel = service._create_sale_order_from_blink(
                data,
                tracker=tracker,
                company=admin_env.company,
                confirm=service._should_confirm_sale_order(event),
            )
            if not sale_order:
                service._update_order_log(
                    order_log,
                    'failed',
                    'No matching Odoo products found. Missing: %s' % ', '.join(missing_products),
                    payment_method=service._normalize_payment_method(data.get('payment_method')),
                    sales_channel_id=sales_channel.id if sales_channel else False,
                    order_type=service._normalize_order_type(data.get('type') or data.get('delivery_type')),
                )
                return {"status": "error", "message": "Products not found in Odoo", "missing_products": missing_products}

            service._run_document_automation(sale_order, event)
            if event != 'accepted' and status_code == 1:
                if service._should_confirm_sale_order('accepted') and sale_order.state not in ('sale', 'done'):
                    sale_order.action_confirm()
                service._run_document_automation(sale_order, 'accepted')

            log_status = 'partial' if missing_products else 'success'
            remarks = 'Sale Order created: %s' % sale_order.name
            if missing_products:
                remarks += '. Missing products skipped: %s' % ', '.join(missing_products)
            service._update_order_log(order_log, log_status, remarks, **{
                'order_id': str(sale_order.id),
                'order_name': sale_order.name,
                'payment_method': sale_order.payment_method,
                'sales_channel_id': sales_channel.id if sales_channel else False,
                'order_type': sale_order.order_type,
            })

            return {
                "status": "success",
                "message": "Sale Order created",
                "order_id": sale_order.id,
                "order_name": sale_order.name,
                "missing_products": missing_products,
            }

        except Exception as error:
            _logger.exception("Blink new order webhook failed.")
            if order_log:
                service._update_order_log(order_log, 'failed', str(error))
            return {
                "status": "error",
                "message": str(error),
                "error_type": type(error).__name__,
            }
