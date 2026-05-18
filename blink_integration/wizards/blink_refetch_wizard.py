# Bilal Saeed 36347
from odoo import models, fields, api, _
from odoo.exceptions import UserError
import requests
import json
import logging
from datetime import datetime, time

_logger = logging.getLogger(__name__)

# Statuses that are considered "terminal" — no point retrying if log exists with these
_TERMINAL_LOG_STATUSES = ('dispatched', 'delivered', 'cancelled')


class BlinkRefetchWizard(models.TransientModel):
    _name = 'blink.refetch.wizard'
    _description = 'Re-fetch Blink Orders'

    fetch_mode = fields.Selection(
        [
            ('ids', 'Specific Order IDs'),
            ('today', "Today's Orders"),
            ('date_range', 'Date/Time Range'),
            ('tracker_logs', 'Failed/Partial Tracker Logs'),
        ],
        string="Re-fetch Mode",
        default='ids',
        required=True,
        help="Choose how Odoo should find Blink orders to check.",
    )
    tracker_id = fields.Many2one(
        'blink.tracker',
        string="Tracker",
        help="Tracker used for API credentials and for selecting failed/partial log rows.",
    )
    blink_order_ids = fields.Char(
        string="Blink Order IDs", 
        help="Comma-separated list of Blink Order IDs (e.g. 26979230, 26979232)", 
    )
    date_from = fields.Datetime(
        string="From",
        help="Start of the Blink order date/time range.",
    )
    date_to = fields.Datetime(
        string="To",
        help="End of the Blink order date/time range.",
    )
    result_html = fields.Html(string="Result Summary", readonly=True)
    state = fields.Selection([
        ('draft', 'Draft'),
        ('done', 'Done'),
    ], string="State", default='draft')

    # ---------------------------------------------------------------------------
    # Private helpers
    # ---------------------------------------------------------------------------

    def _blink_login(self):
        """Authenticate with Blink API using credentials stored in Sales Settings."""
        ICP = self.env['ir.config_parameter'].sudo()
        username = ICP.get_param('blink_integration.api_username', default='').strip()
        password = ICP.get_param('blink_integration.api_password', default='').strip()

        if not username or not password:
            raise UserError(_(
                "Blink API credentials (username/password) are not fully configured. "
                "Current username: '%s'. "
                "Please set them in Sales ▶ Configuration ▶ Settings ▶ Blink Integration."
            ) % (username or "None"))

        login_url = "https://api.blinkco.io/interface/v1/login"
        _logger.info("🔐 Attempting Blink login to: %s with username: %s (Password length: %d)", 
                     login_url, username, len(password) if password else 0)

        payload = {
            "username": username,
            "email": username,
            "password": password
        }
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Odoo/18.0 (BlinkIntegration)"
        }
        try:
            _logger.info("📡 Sending JSON login request...")
            resp = requests.post(login_url, json=payload, headers=headers, timeout=20)
            
            # If JSON fails with 401/415 or empty body, try Form Data as fallback
            if resp.status_code != 200 or not resp.text:
                _logger.warning("⚠️ JSON login failed (HTTP %s). Retrying with Form Data...", resp.status_code)
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                resp = requests.post(login_url, data=payload, headers=headers, timeout=20)

            if resp.status_code != 200:
                _logger.error("❌ Blink login failed for user %s (HTTP %s): %s", username, resp.status_code, resp.text)
                _logger.debug("📥 Response Headers: %s", resp.headers)
                raise UserError(_("Blink login failed (HTTP %s): %s") % (resp.status_code, resp.text))
            
            # Try to parse response
            try:
                body = resp.json()
            except Exception:
                _logger.error("❌ Failed to parse Blink login response as JSON: %s", resp.text)
                raise UserError(_("Blink login returned non-JSON response (HTTP %s).") % resp.status_code)

            token = body.get("access_token")
            if not token:
                _logger.error("❌ Blink login for user %s succeeded but no access_token in response: %s", username, resp.text)
                raise UserError(_("Blink login succeeded but no access_token was returned."))
            
            _logger.info("✅ Blink login successful for user: %s", username)
            return token
        except requests.exceptions.RequestException as e:
            _logger.error("❌ Network error during Blink login for user %s: %s", username, e)
            raise UserError(_("Network error during Blink login: %s") % str(e))

    def _fetch_order_list(self, auth_headers):
        """
        Paginate through getOrderList and return all orders whose
        ordertime falls within [date_from, date_to].
        """
        url = "https://api.blinkco.io/interface/v1/getOrderList"
        matched = []
        page = 1
        date_from = self.date_from
        date_to = self.date_to

        while True:
            try:
                resp = requests.get(url, headers=auth_headers,
                                    params={"page": page}, timeout=30)
                if resp.status_code not in (200, 201):
                    _logger.warning("getOrderList page %s returned HTTP %s", page, resp.status_code)
                    break
                body = resp.json()
            except Exception as e:
                _logger.error("Error fetching getOrderList page %s: %s", page, e)
                break

            orders = body.get("data", [])
            pagination = body.get("pagination", {})

            for order in orders:
                ordertime_str = order.get("ordertime", "")
                try:
                    order_date = fields.Date.from_string(ordertime_str[:10])
                    if date_from <= order_date <= date_to:
                        matched.append(order)
                except Exception:
                    pass  # Skip unparseable dates

            has_more = pagination.get("has_more", False)
            last_page = pagination.get("last_page", 1)
            if not has_more or page >= last_page:
                break
            page += 1

        _logger.info("📋 Finalized getOrderList fetch. Total matched orders: %d", len(matched))
        return matched

    def _get_order_detail(self, auth_headers, blink_order_id):
        """Fetch full order details for a single blink order ID."""
        _logger.info("📡 Fetching details for Blink Order ID: %s", blink_order_id)
        
        # Try getOrderDetail first as it often contains better POS mapping data
        url_detail = "https://api.blinkco.io/interface/v1/getOrderDetail"
        try:
            resp = requests.get(url_detail, headers=auth_headers,
                                params={"order_id": blink_order_id}, timeout=30)
            if resp.status_code in (200, 201):
                data = resp.json().get("data", {})
                if data and (data.get('products') or data.get('items')):
                    _logger.info("✅ Successfully fetched details via getOrderDetail for %s", blink_order_id)
                    return data
        except Exception as e:
            _logger.warning("⚠️ getOrderDetail failed for %s: %s. Falling back to getOrder.", blink_order_id, e)

        # Fallback to getOrder
        url_order = "https://api.blinkco.io/interface/v1/getOrder"
        resp = requests.get(url_order, headers=auth_headers,
                            params={"order_id": blink_order_id}, timeout=30)
        if resp.status_code not in (200, 201):
            _logger.error("❌ Failed to fetch order details for %s: HTTP %s", blink_order_id, resp.status_code)
            raise ValueError("getOrder HTTP %s: %s" % (resp.status_code, resp.text))
        
        _logger.info("✅ Successfully fetched details via getOrder for Blink Order ID: %s", blink_order_id)
        return resp.json().get("data", {})

    def _get_tracker(self, target_date=None):
        """
        Find a blink.tracker based on date. 
        If target_date is provided, try to match tracker's created_date (just the day).
        Fallback to the most recent tracker or any tracker.
        """
        _logger.info("🔎 Searching for Blink Tracker for date: %s", target_date)
        BlinkTracker = self.env['blink.tracker'].sudo()
        domain = []
        if target_date:
            # We assume target_date is a Date or Datetime
            if isinstance(target_date, datetime):
                target_date = target_date.date()
            
            # Start and end of the target day
            start_dt = datetime.combine(target_date, datetime.min.time())
            end_dt = datetime.combine(target_date, datetime.max.time())
            
            domain = [
                ('created_date', '>=', start_dt),
                ('created_date', '<=', end_dt)
            ]
        
        tracker = BlinkTracker.search(domain, order='created_date desc', limit=1)
        
        if not tracker and target_date:
            _logger.info("ℹ️ No tracker found for specific date %s, falling back to global URL match.", target_date)
            # Fallback: find any tracker by URL from settings if date match fails
            ICP = self.env['ir.config_parameter'].sudo()
            api_url = ICP.get_param('blink_integration.api_url', default='https://api.blinkco.io/')
            tracker = BlinkTracker.search([('url', '=', api_url)], limit=1)
        
        if not tracker:
            _logger.info("ℹ️ Still no tracker found. Using first available tracker.")
            tracker = BlinkTracker.search([], limit=1)
            
        if tracker:
            _logger.info("✅ Linked to Tracker: %s (Created Date: %s)", tracker.id, tracker.created_date)
        else:
            _logger.warning("🚨 No Blink Tracker found in the system!")
            
        return tracker

    def _update_or_create_log(self, existing_log, blink_order_id, vals, order_data=None):
        """
        Update an existing blink.order.log entry or create a new one.
        """
        if existing_log:
            update_vals = dict(vals)
            if 'remarks' in update_vals and existing_log.remarks:
                update_vals['remarks'] = existing_log.remarks + " | " + update_vals['remarks']
            existing_log.sudo().write(update_vals)
            _logger.info("📝 Updated log #%s for blink_order_id=%s → status=%s",
                         existing_log.id, blink_order_id, vals.get('status'))
            return existing_log
        else:
            # Determine order date to find correct tracker
            order_date = None
            if order_data and order_data.get('ordertime'):
                try:
                    # Blink ordertime format check (we'll try to parse or just use as is)
                    idt = order_data.get('ordertime')
                    if isinstance(idt, str):
                        order_date = fields.Date.to_date(idt.split(' ')[0])
                except Exception:
                    pass
            
            tracker = self._get_tracker(target_date=order_date)
            
            create_vals = {
                'blink_id': blink_order_id,
                'fetched_type': 'api',
            }
            create_vals.update(vals)
            if tracker:
                create_vals['tracker_id'] = tracker.id
            if order_data:
                if 'response' not in create_vals:
                    create_vals['response'] = json.dumps(order_data)
                ordertime = order_data.get('ordertime')
                if ordertime:
                    create_vals['date'] = ordertime

            log = self.env["blink.order.log"].sudo().create(create_vals)
            _logger.info("📝 Created log #%s for blink_order_id=%s → status=%s",
                         log.id, blink_order_id, vals.get('status'))
            return log

    def _create_sale_order(self, order_data, blink_order_id):
        """
        Create a sale.order in Odoo from a Blink getOrder response dict.
        Returns (sale_order, missing_products_list, sales_channel).
        Does NOT touch blink.order.log — caller handles that.
        """
        _logger.info("📦 Starting Sale Order creation for Blink Order: %s", blink_order_id)
        env = self.env
        company = env.company

        # ---- Customer -------------------------------------------------------
        customer_name = order_data.get("customer_name") or "Blink Customer"
        customer_phone = order_data.get("customer_phone", "")

        partner = env["res.partner"].sudo().search([
            ("name", "=", customer_name),
            "|", ("company_id", "=", False), ("company_id", "=", company.id),
        ], order="company_id desc", limit=1)

        if not partner:
            partner = env["res.partner"].sudo().with_company(company).create({
                "name": customer_name,
                "phone": customer_phone,
                "company_id": company.id,
            })

        # ---- Pricelist ------------------------------------------------------
        pricelist = env["product.pricelist"].sudo().search([
            ("name", "=", "Blink Orders"),
            "|", ("company_id", "=", False), ("company_id", "=", company.id),
        ], order="company_id desc", limit=1)

        if not pricelist:
            pricelist = env["product.pricelist"].sudo().with_company(company).create({
                "name": "Blink Orders",
                "company_id": company.id,
            })

        # ---- Sales Channel --------------------------------------------------
        sales_channel = env["blink.sales.channel"].sudo().search([
            ("name", "=", "Blink Refetch"),
        ], limit=1)
        if not sales_channel:
            sales_channel = env["blink.sales.channel"].sudo().create({
                "name": "Blink Refetch",
            })

        # ---- Fiscal Position ------------------------------------------------
        payment_method = order_data.get("payment_method", "")
        fiscal_position = False

        # ---- Order Lines ----------------------------------------------------
        items = order_data.get("items", [])
        order_lines = []
        missing_products = []

        for item in items:
            # Bilal Saeed - Product searching with multiple fallback keys
            # Webhook uses 'product_id', getOrders API uses 'item_id' or 'blink_product_id'
            search_ids = [
                str(item.get("product_id", "")).strip(),
                str(item.get("blink_product_id", "")).strip(),
                str(item.get("item_id", "")).strip()
            ]
            search_ids = list(set([sid for sid in search_ids if sid])) # Unique non-empty IDs
            
            # Better name recovery for logs
            product_name = (item.get("name") or 
                            (item.get("details") or "").split("~")[0].strip() or 
                            "Unknown Product")
            
            quantity = float(item.get("quantity", 1))
            # Fallback chain for price
            price_unit = float(item.get("item_price", item.get("unit_price", 0.0)))
            if price_unit == 0 and item.get("price"):
                # Sometimes 'price' is total price, so div by qty
                price_unit = float(item.get("price")) / quantity if quantity else float(item.get("price"))
            
            product = False
            for sid in search_ids:
                product = env["product.product"].sudo().search([
                    ("default_code", "=", sid)
                ], order="id desc", limit=1)
                if product:
                    # Bilal Saeed: Fix for bi_product_secondary_uom crash
                    if hasattr(product, 'secondary_uom') and product.secondary_uom and not product.secondary_uom_id:
                        _logger.info(f"🔧 Fixing inconsistent secondary UOM for product: {product.display_name}")
                        product.sudo().write({'secondary_uom': False})
                    break
            
            if not product:
                # Last resort: Try searching by Name
                product = env["product.product"].sudo().search([
                    ("name", "=", product_name),
                    '|', ("company_id", "=", False), ("company_id", "=", company.id)
                ], order="id desc", limit=1)
                if product:
                    _logger.info("✅ Product matched by NAME fallback: %s", product_name)

                if not product:
                    _logger.warning("❌ Product not found for search IDs: %s (Name: %s). Raw Item: %s", 
                                    search_ids, product_name, json.dumps(item))
                    missing_products.append({
                        'name': product_name,
                        'ids': search_ids,
                        'raw': item
                    })
                    continue
            order_lines.append((0, 0, {
                "product_id": product.id,
                "product_uom_qty": quantity,
                "qty_delivered": quantity,
                "price_unit": price_unit,
                "product_uom": product.uom_id.id,
                "name": product_name,
            }))

        # Delivery charges line
        delivery_charges = float(order_data.get("delivery_charges", 0.0))
        if delivery_charges > 0:
            delivery_product = env["product.product"].sudo().search([
                ("name", "ilike", "blink delivery charges"),
            ], limit=1)
            if delivery_product:
                order_lines.append((0, 0, {
                    "product_id": delivery_product.id,
                    "product_uom_qty": 1,
                    "qty_delivered": 1,
                    "price_unit": delivery_charges,
                    "product_uom": delivery_product.uom_id.id,
                    "name": delivery_product.name,
                }))

        if not order_lines:
            # Bilal Saeed - Return the structured missing info instead of raising blindly
            return False, missing_products, False

        # ---- Create Sale Order ----------------------------------------------
        order_key = order_data.get("unique_code", "")
        delivery_type = (order_data.get("delivery_type") or "DELIVERY").upper()

        sale_order = env["sale.order"].sudo().with_company(company).create({
            "partner_id": partner.id,
            "company_id": company.id,
            "blink_order_id": blink_order_id,
            "note": "Blink Order: %s | Payment: %s | Re-fetched manually" % (order_key, payment_method),
            "fiscal_position_id": fiscal_position.id if fiscal_position else False,
            "order_line": order_lines,
            "sales_channel_id": sales_channel.id,
            "is_blink_order": True,
            "payment_method": payment_method,
            "order_type": delivery_type,
            "blink_order_status": "1",
            "blink_order_key": order_key,
            "pricelist_id": pricelist.id,
        })
        sale_order.name = "Blink_" + sale_order.name
        sale_order.action_confirm()

        _logger.info("✅ Sale order created & confirmed: %s (blink_order_id=%s)", sale_order.name, blink_order_id)
        return sale_order, missing_products, sales_channel

    # ---------------------------------------------------------------------------
    # Main action
    # ---------------------------------------------------------------------------

    def _action_refetch_orders_generic(self):
        if not self.blink_order_ids:
            raise UserError(_("Please provide at least one Blink Order ID."))

        service = self.env['blink.tracker'].sudo()
        tracker = service._get_or_create_tracker()
        token = service._blink_login()
        headers = service._blink_headers(token)

        blink_order_ids = list(dict.fromkeys(
            order_id.strip() for order_id in self.blink_order_ids.split(',') if order_id.strip()
        ))
        stats = {
            'created': [],
            'updated': [],
            'failed': [],
        }

        for blink_order_id in blink_order_ids:
            try:
                order_data = service._fetch_blink_order_detail(headers, blink_order_id)
                existing_order = self.env['sale.order'].sudo().search([
                    ('blink_order_id', '=', blink_order_id),
                ], limit=1)

                if existing_order:
                    log = service._update_or_create_order_log(blink_order_id, {
                        'tracker_id': tracker.id,
                        'order_id': str(existing_order.id),
                        'order_name': existing_order.name,
                        'status': 'success',
                        'remarks': _('Re-fetched from Blink; Sale Order already exists.'),
                        'payment_method': existing_order.payment_method,
                        'sales_channel_id': existing_order.sales_channel_id.id,
                        'order_type': existing_order.order_type,
                        'response': json.dumps(order_data),
                    }, data=order_data)
                    stats['updated'].append((blink_order_id, existing_order.name, log.id))
                    continue

                event = service._blink_event_from_status(order_data.get('status'))
                sale_order, missing_products, sales_channel = service._create_sale_order_from_blink(
                    order_data,
                    tracker=tracker,
                    company=self.env.company,
                    confirm=service._should_confirm_sale_order(event),
                )
                if not sale_order:
                    message = _('No matching Odoo products found: %s') % ', '.join(missing_products)
                    service._update_or_create_order_log(blink_order_id, {
                        'tracker_id': tracker.id,
                        'status': 'failed',
                        'remarks': message,
                        'response': json.dumps(order_data),
                    }, data=order_data)
                    stats['failed'].append((blink_order_id, message))
                    continue

                service._run_document_automation(sale_order, event)

                status = 'partial' if missing_products else 'success'
                remarks = _('Re-fetched from Blink; Sale Order created.')
                if missing_products:
                    remarks += _(' Missing products skipped: %s') % ', '.join(missing_products)
                log = service._update_or_create_order_log(blink_order_id, {
                    'tracker_id': tracker.id,
                    'order_id': str(sale_order.id),
                    'order_name': sale_order.name,
                    'status': status,
                    'remarks': remarks,
                    'payment_method': sale_order.payment_method,
                    'sales_channel_id': sales_channel.id if sales_channel else False,
                    'order_type': sale_order.order_type,
                    'response': json.dumps(order_data),
                }, data=order_data)
                stats['created'].append((blink_order_id, sale_order.name, log.id))

            except Exception as error:
                _logger.exception("Failed to re-fetch Blink order %s", blink_order_id)
                service._update_or_create_order_log(blink_order_id, {
                    'tracker_id': tracker.id,
                    'status': 'failed',
                    'remarks': str(error),
                })
                stats['failed'].append((blink_order_id, str(error)))

        self.write({
            'result_html': self._build_generic_result_html(stats),
            'state': 'done',
        })
        return self._reload_wizard()

    def _build_generic_result_html(self, stats):
        html = ["<div>"]
        if stats['created']:
            html.append("<h4>Created Sale Orders</h4><ul>")
            for blink_order_id, order_name, log_id, _automation in stats['created']:
                html.append("<li><b>%s</b>: %s (log #%s)</li>" % (blink_order_id, order_name, log_id))
            html.append("</ul>")
        if stats['updated']:
            html.append("<h4>Refreshed Existing Sale Orders</h4><ul>")
            for blink_order_id, order_name, log_id, _automation in stats['updated']:
                html.append("<li><b>%s</b>: %s (log #%s)</li>" % (blink_order_id, order_name, log_id))
            html.append("</ul>")
        if stats.get('skipped'):
            html.append("<h4>Skipped</h4><ul>")
            for skipped in stats['skipped']:
                blink_order_id = skipped[0]
                message = skipped[1] if len(skipped) > 1 else _("Skipped")
                html.append("<li><b>%s</b>: %s</li>" % (blink_order_id, message))
            html.append("</ul>")
        if stats['failed']:
            html.append("<h4>Failed</h4><ul>")
            for blink_order_id, message in stats['failed']:
                html.append("<li><b>%s</b>: %s</li>" % (blink_order_id, message))
            html.append("</ul>")
        if not any(stats.values()):
            html.append("<p>No Blink orders were processed.</p>")
        html.append("</div>")
        return "".join(html)

    def action_refetch_orders(self):
        """
        Login to Blink, fetch orders in the chosen date range, and sync missing ones.
        """
        self.ensure_one()
        service = self.env['blink.tracker'].sudo()
        tracker = self.tracker_id or service._get_or_create_tracker()
        explicit = self.fetch_mode == 'ids'

        if self.fetch_mode == 'ids':
            if not self.blink_order_ids:
                raise UserError(_("Please provide at least one Blink Order ID."))
            blink_order_ids = [
                order_id.strip() for order_id in self.blink_order_ids.split(',') if order_id.strip()
            ]
            stats = service._sync_blink_order_ids(blink_order_ids, tracker=tracker, explicit=True, source='manual')
        elif self.fetch_mode == 'today':
            today = fields.Date.context_today(self)
            date_from = datetime.combine(today, time.min)
            date_to = datetime.combine(today, time.max)
            stats = service._sync_blink_orders_from_range(
                date_from=date_from,
                date_to=date_to,
                tracker=tracker,
                source='today',
            )
        elif self.fetch_mode == 'date_range':
            if not self.date_from or not self.date_to:
                raise UserError(_("Please provide both From and To date/time values."))
            if self.date_from > self.date_to:
                raise UserError(_("The From date/time must be before the To date/time."))
            stats = service._sync_blink_orders_from_range(
                date_from=self.date_from,
                date_to=self.date_to,
                tracker=tracker,
                source='date_range',
            )
        else:
            domain = [('blink_id', '!=', False), ('status', 'in', ('failed', 'partial'))]
            if tracker:
                domain.append(('tracker_id', '=', tracker.id))
            logs = self.env['blink.order.log'].sudo().search(domain, order='date desc', limit=service._refetch_max_orders())
            blink_order_ids = logs.mapped('blink_id')
            if not blink_order_ids:
                raise UserError(_("No failed or partial Blink tracker logs were found to refresh."))
            stats = service._sync_blink_order_ids(blink_order_ids, tracker=tracker, source='tracker_logs')

        self.write({
            'result_html': self._build_generic_result_html(stats),
            'state': 'done'
        })
        return self._reload_wizard()
        # -- Login --
        token = self._blink_login()
        auth_headers = {
            "Authorization": "Bearer %s" % token,
            "Content-Type": "application/json",
        }

        # -- Parse IDs --
        if not self.blink_order_ids:
            raise UserError(_("Please provide at least one Blink Order ID."))
        
        # Parse comma-separated IDs
        raw_ids = [x.strip() for x in self.blink_order_ids.split(",") if x.strip()]
        # Remove duplicates while preserving order
        clean_ids = list(dict.fromkeys(raw_ids))
        
        orders_in_range = [{"id": oid} for oid in clean_ids]

        if not orders_in_range:
            self.write({
                'result_html': _("<p>No Blink orders found in the selected date range.</p>"),
                'state': 'done'
            })
            return self._reload_wizard()

        stats = {
            'fixed_skipped': [],  # In SO, NOT in Logs
            'fixed_failed': [],   # NOT in SO, In Logs
            'fixed_missed': [],   # NOT in SO, NOT in Logs
            'already_synced': [], # In SO, In Logs
            'errors': []          # Failed to fix
        }

        _logger.info("🚀 Starting re-fetch process for %d orders...", len(orders_in_range))
        for index, summary in enumerate(orders_in_range):
            blink_order_id = str(summary.get("id", "")).strip()
            if not blink_order_id:
                continue

            _logger.info("🔄 [%d/%d] Processing Blink Order ID: %s", index + 1, len(orders_in_range), blink_order_id)
            
            # Check if order log exists
            existing_log = self.env["blink.order.log"].sudo().search([
                ("blink_id", "=", blink_order_id),
            ], limit=1)

            # Check if Sale Order exists
            existing_so = self.env["sale.order"].sudo().search([
                ("blink_order_id", "=", blink_order_id),
            ], limit=1)

            # 1. Already Synced (Success) -> Re-fetch anyway to update status!
            if existing_so and existing_log:
                _logger.info("🔄 Blink Order %s is already synced (SO: %s). Fetching details from Blink to update status if needed...", blink_order_id, existing_so.name)
                try:
                    order_data = self._get_order_detail(auth_headers, blink_order_id)
                    blink_status_map = {
                        "PENDING": "0",
                        "ACCEPTED": "1",
                        "REJECTED": "2",
                        "DISPATCHED": "3",
                        "DELIVERED": "4"
                    }
                    raw_status = (order_data.get("status") or "").upper()
                    new_blink_status = blink_status_map.get(raw_status)
                    
                    if new_blink_status and getattr(existing_so, 'blink_order_status', False) != new_blink_status:
                        existing_so.sudo().write({'blink_order_status': new_blink_status})
                        
                    # Default assumption is it was successful if it created a Sale Order
                    self._update_or_create_log(existing_log, blink_order_id, {
                        'status': 'success',
                        'remarks': f"Refetched and updated status directly. Current Blink API Status: {raw_status}",
                        'response': json.dumps(order_data),
                    }, order_data=order_data)
                    
                    _logger.info("✅ Updated status for already synced SO %s to '%s'", existing_so.name, raw_status)
                    stats['already_synced'].append((blink_order_id, f"Refetched and updated. Status: {raw_status}"))
                except Exception as e:
                    _logger.error("❌ Failed to update already synced SO %s: %s", existing_so.name, e)
                    stats['errors'].append((blink_order_id, f"Failed to update synced order: {str(e)}", None))

                continue

            # 2. Skipped Orders (In SO, NOT in Logs)
            elif existing_so and not existing_log:
                _logger.info("🔄 Found existing SO %s for Blink Order %s without log (Skipped Order). Synchronizing...", existing_so.name, blink_order_id)
                try:
                    order_data = self._get_order_detail(auth_headers, blink_order_id)
                    payment_method = order_data.get("payment_method", "Cash")
                    delivery_type = (order_data.get("delivery_type") or "DELIVERY").upper()
                    
                    self._update_or_create_log(None, blink_order_id, {
                        'status': 'success',
                        'order_id': str(existing_so.id),
                        'order_name': existing_so.name,
                        'payment_method': payment_method,
                        'order_type': delivery_type,
                        'remarks': _("Synchronized log for existing Sale Order during re-fetch."),
                        'response': json.dumps(order_data),
                    }, order_data=order_data)
                    _logger.info("✅ Successfully synchronized log for existing SO %s", existing_so.name)
                    stats['fixed_skipped'].append((blink_order_id, f"Created missing log for SO {existing_so.name}"))
                except Exception as e:
                    _logger.error("❌ Failed to create missing log for SO %s: %s", existing_so.name, e)
                    stats['errors'].append((blink_order_id, f"Failed to create missing log: {str(e)}", None))

            # 3. Failed Orders (In Logs, NOT in SO)
            elif existing_log and not existing_so:
                _logger.info("🔄 Found existing Log for Blink Order %s but missing SO (Failed Order). Refetching...", blink_order_id)
                try:
                    order_data = self._get_order_detail(auth_headers, blink_order_id)
                    sale_order, missing, sales_channel = self._create_sale_order(order_data, blink_order_id)
                    
                    if not sale_order:
                        # Mappings failed
                        missing_names = [m.get('name') for m in missing if isinstance(m, dict)]
                        err_msg = _("No products matched in Odoo. Missing: %s") % (", ".join(missing_names))
                        _logger.error("❌ Order %s – mapping failed: %s", blink_order_id, err_msg)
                        self._update_or_create_log(existing_log, blink_order_id, {
                            'status': 'failed',
                            'remarks': err_msg,
                        }, order_data=order_data)
                        stats['errors'].append((blink_order_id, err_msg, order_data))
                        continue

                    payment_method = order_data.get("payment_method", "Cash")
                    delivery_type = (order_data.get("delivery_type") or "DELIVERY").upper()
                    new_status = 'partial' if missing else 'success'

                    self._update_or_create_log(existing_log, blink_order_id, {
                        'status': new_status,
                        'order_id': str(sale_order.id),
                        'order_name': sale_order.name,
                        'payment_method': payment_method,
                        'order_type': delivery_type,
                        'sales_channel_id': sales_channel.id,
                        'remarks': "Re-fetched Failed Order. %s" % (
                            " Missing products: " + ", ".join([m['name'] for m in missing]) if missing else ""
                        ),
                        'response': json.dumps(order_data),
                    }, order_data=order_data)
                    
                    stats['fixed_failed'].append((blink_order_id, f"Created SO {sale_order.name}"))

                except Exception as e:
                    err_msg = str(e)
                    _logger.error("❌ Failed Order %s – re-fetch failed: %s", blink_order_id, err_msg)
                    self._update_or_create_log(existing_log, blink_order_id, {
                        'status': 'failed',
                        'remarks': "Refetch failed: %s" % err_msg,
                    })
                    stats['errors'].append((blink_order_id, err_msg, order_data if 'order_data' in locals() else None))

            # 4. Missed Orders (NOT in Logs, NOT in SO)
            elif not existing_log and not existing_so:
                _logger.info("🔄 Missed Order %s found (NOT in Logs, NOT in SO). Creating SO and Log...", blink_order_id)
                try:
                    order_data = self._get_order_detail(auth_headers, blink_order_id)
                    sale_order, missing, sales_channel = self._create_sale_order(order_data, blink_order_id)
                    
                    if not sale_order:
                        # Mappings failed
                        missing_names = [m.get('name') for m in missing if isinstance(m, dict)]
                        err_msg = _("No products matched in Odoo. Missing: %s") % (", ".join(missing_names))
                        _logger.error("❌ Order %s – mapping failed: %s", blink_order_id, err_msg)
                        self._update_or_create_log(None, blink_order_id, {
                            'status': 'failed',
                            'remarks': err_msg,
                        }, order_data=order_data)
                        stats['errors'].append((blink_order_id, err_msg, order_data))
                        continue

                    payment_method = order_data.get("payment_method", "Cash")
                    delivery_type = (order_data.get("delivery_type") or "DELIVERY").upper()
                    new_status = 'partial' if missing else 'success'

                    self._update_or_create_log(None, blink_order_id, {
                        'status': new_status,
                        'order_id': str(sale_order.id),
                        'order_name': sale_order.name,
                        'payment_method': payment_method,
                        'order_type': delivery_type,
                        'sales_channel_id': sales_channel.id,
                        'remarks': "Re-fetched Missed Order. %s" % (
                            " Missing products: " + ", ".join([m['name'] for m in missing]) if missing else ""
                        ),
                        'response': json.dumps(order_data),
                    }, order_data=order_data)

                    stats['fixed_missed'].append((blink_order_id, f"Created SO {sale_order.name} & Log"))

                except Exception as e:
                    err_msg = str(e)
                    _logger.error("❌ Missed Order %s – re-fetch failed: %s", blink_order_id, err_msg)
                    self._update_or_create_log(None, blink_order_id, {
                        'status': 'failed',
                        'remarks': "Refetch failed: %s" % err_msg,
                    })
                    stats['errors'].append((blink_order_id, err_msg, order_data if 'order_data' in locals() else None))

        _logger.info("🏁 Re-fetch complete. Stats: Missed Orders Fixed=%d, Failed Orders Fixed=%d, Skipped Orders Fixed=%d, Errors=%d",
                     len(stats['fixed_missed']), len(stats['fixed_failed']), len(stats['fixed_skipped']), len(stats['errors']))

        # Build HTML Summary
        summary_html = ["<div style='font-family: sans-serif; line-height: 1.6;'>"]
        
        if stats['fixed_skipped']:
            summary_html.append("<h4 style='color: #17a2b8; margin-bottom: 5px;'>⏩ Skipped Orders Fixed (Created Missing Logs)</h4><ul>")
            for bid, name in stats['fixed_skipped']:
                summary_html.append(f"<li><b>{bid}</b> → {name}</li>")
            summary_html.append("</ul>")

        if stats['fixed_failed']:
            summary_html.append("<h4 style='color: #ffc107; margin-bottom: 5px;'>🔄 Failed Orders Fixed (Created Missing Sale Orders)</h4><ul>")
            for bid, name in stats['fixed_failed']:
                summary_html.append(f"<li><b>{bid}</b> → {name}</li>")
            summary_html.append("</ul>")

        if stats['fixed_missed']:
            summary_html.append("<h4 style='color: #28a745; margin-bottom: 5px;'>✅ Missed Orders Fixed (Created SO & Log)</h4><ul>")
            for bid, name in stats['fixed_missed']:
                summary_html.append(f"<li><b>{bid}</b> → {name}</li>")
            summary_html.append("</ul>")

        if stats['errors']:
            summary_html.append("<h4 style='color: #dc3545; margin-bottom: 5px;'>❌ Errors / Failed to Fix</h4><ul>")
            for bid, err, raw in stats['errors']:
                summary_html.append(f"<li><b>{bid}</b>: {err}")
                if raw:
                    summary_html.append("<br/><details style='font-size: 11px; color: #666; margin-top: 5px;'>")
                    summary_html.append("<summary>Show Raw Data (Debug)</summary>")
                    summary_html.append(f"<pre style='background: #f8f9fa; padding: 5px; border: 1px solid #ddd;'>{json.dumps(raw, indent=2)}</pre>")
                    summary_html.append("</details>")
                summary_html.append("</li>")
            summary_html.append("</ul>")

        if stats['already_synced']:
            summary_html.append("<h4 style='color: #6c757d; margin-bottom: 5px;'>⏭️ Already Synced (No actions needed)</h4><ul>")
            for bid, reason in stats['already_synced']:
                summary_html.append(f"<li><b>{bid}</b>: {reason}</li>")
            summary_html.append("</ul>")

        summary_html.append("</div>")
        
        self.write({
            'result_html': "".join(summary_html),
            'state': 'done'
        })
        return self._reload_wizard()

    def _reload_wizard(self):
        return {
            "type": "ir.actions.act_window",
            "res_model": "blink.refetch.wizard",
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }
# Bilal Saeed 36347
