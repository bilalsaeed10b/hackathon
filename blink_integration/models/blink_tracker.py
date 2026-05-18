import logging
import json

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare

from .blink_process_logging import bind_blink_order_log, blink_order_log_capture

_logger = logging.getLogger(__name__)

class BlinkTracker(models.Model):
    _name = 'blink.tracker'
    _description = 'Blink API Tracker'
    _rec_name = 'url'

    url = fields.Char(
        string="API URL",
        required=True,
        default=lambda self: self._get_blink_api_url(),
        help="Blink API base URL used by this tracker when fetching orders manually.",
    )
    username = fields.Char(
        string="Username",
        default=lambda self: self.env['ir.config_parameter'].sudo().get_param(
            'blink_integration.api_username', default=''
        ),
        help="Blink username used by this tracker. Defaults from Blink Integration settings.",
    )
    password = fields.Char(
        string="Password",
        default=lambda self: self.env['ir.config_parameter'].sudo().get_param(
            'blink_integration.api_password', default=''
        ),
        help="Blink password used by this tracker. Defaults from Blink Integration settings.",
    )

    created_date = fields.Datetime(
        string="Created Date",
        readonly=True,
        default=fields.Datetime.now,
        help="Date and time when this tracker configuration was created.",
    )
    last_fetched = fields.Datetime(
        string="Last Fetched",
        readonly=True,
        default=fields.Datetime.now,
        help="Date and time of the last manual Blink order fetch.",
    )

    order_log_ids = fields.One2many(
        'blink.order.log',
        'tracker_id',
        string="Order Logs",
        help="History of Blink orders processed by this tracker.",
    )
    has_failed_order_logs = fields.Boolean(
        string="Has Failed Order Logs",
        compute='_compute_has_failed_order_logs',
    )
    customer_ids = fields.One2many(
        'blink.customer',
        'tracker_id',
        string="Customers",
        help="Customer details captured from Blink order payloads.",
    )
    product_ids = fields.One2many(
        'blink.product',
        'tracker_id',
        string="Products",
        help="Products and mapping values captured from Blink order payloads.",
    )

    @api.depends('order_log_ids.status')
    def _compute_has_failed_order_logs(self):
        for tracker in self:
            tracker.has_failed_order_logs = any(
                log.status in ('failed', 'partial') for log in tracker.order_log_ids
            )

    def _get_blink_api_url(self):
        return (self.env['ir.config_parameter'].sudo().get_param(
            'blink_integration.api_url', default='https://api.blinkco.io'
        ) or 'https://api.blinkco.io').rstrip('/')

    def _blink_endpoint(self, path):
        base_url = self.url.rstrip('/') if len(self) == 1 and self.url else self._get_blink_api_url()
        return "%s/%s" % (base_url, path.lstrip('/'))

    def _get_blink_credentials(self, username=None, password=None):
        icp = self.env['ir.config_parameter'].sudo()
        username = (username or icp.get_param('blink_integration.api_username', default='') or '').strip()
        password = (password or icp.get_param('blink_integration.api_password', default='') or '').strip()
        if not username or not password:
            raise UserError(_(
                "Blink API credentials are not configured. Set the username and password in Blink Integration settings."
            ))
        return username, password

    def _blink_login(self, username=None, password=None):
        username, password = self._get_blink_credentials(username=username, password=password)
        payload = {
            'username': username,
            'email': username,
            'password': password,
        }
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'Odoo Blink Integration',
        }
        login_url = self._blink_endpoint('/interface/v1/login')

        try:
            response = requests.post(login_url, json=payload, headers=headers, timeout=20)
            if response.status_code != 200:
                form_headers = dict(headers, **{'Content-Type': 'application/x-www-form-urlencoded'})
                response = requests.post(login_url, data=payload, headers=form_headers, timeout=20)
        except requests.exceptions.RequestException as error:
            raise UserError(_("Could not connect to Blink login API: %s") % error) from error

        if response.status_code != 200:
            raise UserError(_("Blink login failed (HTTP %s): %s") % (response.status_code, response.text))

        try:
            body = response.json()
        except ValueError as error:
            raise UserError(_("Blink login returned a non-JSON response.")) from error

        token = body.get('access_token')
        if not token:
            raise UserError(_("Blink login succeeded but no access token was returned."))
        return token

    def _blink_headers(self, token):
        return {
            'Authorization': 'Bearer %s' % token,
            'Content-Type': 'application/json',
        }

    def _get_or_create_tracker(self):
        url = self._get_blink_api_url()
        username = self.env['ir.config_parameter'].sudo().get_param('blink_integration.api_username', default='') or ''
        tracker = self.sudo().search([('url', '=', url), ('username', '=', username)], limit=1)
        if tracker:
            return tracker
        return self.sudo().create({
            'url': url,
            'username': username,
            'password': self.env['ir.config_parameter'].sudo().get_param('blink_integration.api_password', default='') or '',
        })

    def _get_config_record(self, model_name, parameter):
        value = self.env['ir.config_parameter'].sudo().get_param(parameter, default='')
        try:
            record_id = int(value or 0)
        except (TypeError, ValueError):
            record_id = 0
        return self.env[model_name].sudo().browse(record_id).exists()

    def _get_product_mapping(self):
        mapping = self.env['ir.config_parameter'].sudo().get_param(
            'blink_integration.product_mapping', default='sku'
        )
        if mapping == 'sku_then_pos':
            return 'sku'
        if mapping == 'pos_then_sku':
            return 'blink_product_id'
        allowed = ('sku', 'barcode', 'blink_product_id')
        return mapping if mapping in allowed else 'sku'

    def _get_product_mapping_sequence(self):
        sequence = self.env['ir.config_parameter'].sudo().get_param(
            'blink_integration.product_mapping_sequence', default='primary_only'
        )
        if sequence in ('primary_only', 'sku_then_pos', 'pos_then_sku'):
            return sequence
        legacy_mapping = self.env['ir.config_parameter'].sudo().get_param(
            'blink_integration.product_mapping', default='sku'
        )
        if legacy_mapping in ('sku_then_pos', 'pos_then_sku'):
            return legacy_mapping
        return 'primary_only'

    def _get_pos_mapping_target_field(self):
        target_field = self.env['ir.config_parameter'].sudo().get_param(
            'blink_integration.pos_mapping_target_field', default='default_code'
        )
        allowed = ('default_code', 'barcode')
        return target_field if target_field in allowed else 'default_code'

    def _get_duplicate_product_policy(self):
        policy = self.env['ir.config_parameter'].sudo().get_param(
            'blink_integration.product_duplicate_policy', default='newest'
        )
        return policy if policy in ('newest', 'oldest', 'error') else 'newest'

    def _get_config_selection(self, parameter, default, allowed_values):
        value = self.env['ir.config_parameter'].sudo().get_param(parameter, default=default)
        return value if value in allowed_values else default

    def _get_config_bool(self, parameter, default=False):
        value = self.env['ir.config_parameter'].sudo().get_param(parameter, default=str(default))
        if isinstance(value, bool):
            return value
        return str(value).lower() in ('1', 'true', 'yes', 'on')

    def _get_config_int(self, parameter, default=0):
        value = self.env['ir.config_parameter'].sudo().get_param(parameter, default=default)
        try:
            return int(value or default)
        except (TypeError, ValueError):
            return default

    def _sale_order_creation_timing(self):
        return self._get_config_selection(
            'blink_integration.sale_order_creation_timing',
            'accepted',
            ('received', 'accepted'),
        )

    def _auto_confirm_timing(self):
        return self._get_config_selection(
            'blink_integration.auto_confirm_timing',
            'accepted',
            ('manual', 'received', 'accepted'),
        )

    def _delivery_validation_timing(self):
        return self._get_config_selection(
            'blink_integration.delivery_validation_timing',
            'dispatched',
            ('never', 'accepted', 'dispatched', 'delivered'),
        )

    def _invoice_timing(self):
        return self._get_config_selection(
            'blink_integration.invoice_timing',
            'delivered',
            ('never', 'accepted', 'dispatched', 'delivered'),
        )

    def _payment_timing(self):
        return self._get_config_selection(
            'blink_integration.payment_timing',
            'delivered',
            ('never', 'with_invoice', 'accepted', 'dispatched', 'delivered'),
        )

    def _auto_create_service_products(self):
        return self._get_config_bool('blink_integration.auto_create_service_products', default=True)

    def _refetch_existing_order_action(self):
        return self._get_config_selection(
            'blink_integration.refetch_existing_order_action',
            'log_status',
            ('skip', 'log_status', 'documents'),
        )

    def _refetch_create_missing_orders(self):
        return self._get_config_bool('blink_integration.refetch_create_missing_orders', default=True)

    def _refetch_skip_terminal_logs(self):
        return self._get_config_bool('blink_integration.refetch_skip_terminal_logs', default=True)

    def _refetch_page_limit(self):
        return max(self._get_config_int('blink_integration.refetch_page_limit', default=5), 1)

    def _refetch_max_orders(self):
        return max(self._get_config_int('blink_integration.refetch_max_orders', default=100), 1)

    def _should_create_sale_order(self, data, event):
        timing = self._sale_order_creation_timing()
        if timing == 'received':
            return True
        return self._blink_event_reached(event, 'accepted')

    def _should_confirm_sale_order(self, event):
        timing = self._auto_confirm_timing()
        return timing != 'manual' and self._blink_event_reached(event, timing)

    def _blink_order_id(self, data):
        return str(
            data.get('blink_order_id')
            or data.get('order_id')
            or data.get('id')
            or ''
        ).strip()

    def _blink_status_code(self, status):
        if status is None or status == '':
            return 0
        if isinstance(status, int):
            return status
        status_text = str(status).strip()
        if status_text.isdigit():
            return int(status_text)
        return {
            'PENDING': 0,
            'RECEIVED': 0,
            'ACCEPTED': 1,
            'READY': 6,
            'DISPATCHED': 2,
            'DELIVERED': 3,
            'REJECTED': 4,
            'CANCELLED': 4,
            'CANCELED': 4,
        }.get(status_text.upper(), 0)

    def _blink_event_from_status(self, status):
        status_code = self._blink_status_code(status)
        if status_code == 3:
            return 'delivered'
        if status_code == 2:
            return 'dispatched'
        if status_code in (1, 6):
            return 'accepted'
        return 'received'

    def _blink_event_reached(self, current_event, target_event):
        sequence = {
            'received': 1,
            'accepted': 2,
            'dispatched': 3,
            'delivered': 4,
        }
        return sequence.get(current_event, 0) >= sequence.get(target_event, 0)

    def _normalize_payment_method(self, payment_method):
        payment_text = str(payment_method or '').lower()
        if 'card' in payment_text:
            return 'Card'
        if 'online' in payment_text:
            return 'Online'
        if 'bank' in payment_text or 'transfer' in payment_text:
            return 'Bank'
        return 'Cash'

    def _normalize_order_type(self, order_type):
        order_type = str(order_type or '').upper().replace('_', '-')
        if 'PICK' in order_type:
            return 'PICK-UP'
        return 'DELIVERY'

    def _coerce_float(self, value, default=0.0):
        try:
            return float(value if value not in (None, '') else default)
        except (TypeError, ValueError):
            return default

    def _iter_order_items(self, data):
        items = data.get('products') or data.get('items') or data.get('order_items') or []
        return items if isinstance(items, list) else []

    def _iter_options(self, item):
        options = item.get('options') or item.get('modifiers') or item.get('modifier_options') or []
        return options if isinstance(options, list) else []

    def _values_from_keys(self, item, keys):
        seen = set()
        values = []
        for key in keys:
            value = str(item.get(key) or '').strip()
            if value and value not in seen:
                seen.add(value)
                values.append(value)
        return values

    def _blink_sku_values(self, item, is_option=False):
        keys = ['sku', 'product_sku', 'default_code', 'internal_reference', 'code']
        if is_option:
            keys = ['modifier_option_sku', 'option_sku', 'modifier_option_code', 'option_code'] + keys
        return self._values_from_keys(item, keys)

    def _blink_pos_mapping_values(self, item, is_option=False):
        keys = [
            'pos_mapping_id',
            'pos_mapping',
            'mapping_id',
            'product_mapping_id',
            'product_id',
            'blink_product_id',
            'blink_item_id',
            'item_id',
            'id',
        ]
        if is_option:
            keys = [
                'modifier_option_pos_mapping_id',
                'option_pos_mapping_id',
                'modifier_option_mapping_id',
                'option_mapping_id',
                'modifier_option_id',
                'blink_modifier_option_id',
                'sub_option_id',
                'option_id',
            ] + keys
        return self._values_from_keys(item, keys)

    def _product_match_attempts(self, item, is_option=False):
        mapping = self._get_product_mapping()
        sequence = self._get_product_mapping_sequence()
        sku_values = self._blink_sku_values(item, is_option=is_option)
        pos_values = self._blink_pos_mapping_values(item, is_option=is_option)
        pos_target_field = self._get_pos_mapping_target_field()
        sku_target_field = 'barcode' if mapping == 'barcode' else 'default_code'
        sku_attempt = (sku_target_field, sku_values, _('Blink SKU'))
        pos_attempt = (pos_target_field, pos_values, _('Blink POS Mapping ID'))

        if sequence == 'sku_then_pos':
            return [sku_attempt, pos_attempt]
        if sequence == 'pos_then_sku':
            return [pos_attempt, sku_attempt]

        if mapping == 'barcode':
            return [sku_attempt]
        if mapping == 'blink_product_id':
            return [pos_attempt]
        return [sku_attempt]

    def _find_product_for_blink_item(self, item, is_option=False):
        Product = self.env['product.product'].sudo()
        duplicate_policy = self._get_duplicate_product_policy()
        order = 'id asc' if duplicate_policy == 'oldest' else 'id desc'

        for field_name, candidates, source_label in self._product_match_attempts(item, is_option=is_option):
            for candidate in candidates:
                domain = [(field_name, '=', candidate)]
                if duplicate_policy == 'error' and Product.search_count(domain) > 1:
                    raise UserError(_(
                        "Multiple Odoo products match %(source)s '%(value)s' on %(field)s. "
                        "Fix duplicate product data or change the duplicate match policy in Blink settings."
                    ) % {
                        'source': source_label,
                        'value': candidate,
                        'field': field_name,
                    })
                product = Product.search(domain, order=order, limit=1)
                if product and product.uom_id:
                    return product, candidate
                if product:
                    _logger.warning(
                        "Blink product candidate %s matched %s on %s but the product has no UoM.",
                        candidate,
                        product.display_name,
                        field_name,
                    )
        return Product.browse(), False

    def _get_or_create_service_product(self, default_code, name):
        Product = self.env['product.product'].sudo()
        product = Product.search([('default_code', '=', default_code)], limit=1)
        if product:
            return product

        uom_unit = self.env.ref('uom.product_uom_unit', raise_if_not_found=False)
        values = {
            'name': name,
            'default_code': default_code,
            'type': 'service',
            'sale_ok': True,
            'purchase_ok': False,
            'list_price': 0.0,
        }
        if uom_unit:
            values.update({
                'uom_id': uom_unit.id,
                'uom_po_id': uom_unit.id,
            })
        return Product.create(values)

    def _record_blink_product(self, tracker, item, product=False, mapping_value=False, is_option=False):
        pos_values = self._blink_pos_mapping_values(item, is_option=is_option)
        blink_product_id = pos_values[0] if pos_values else ''
        if not blink_product_id and not mapping_value:
            return self.env['blink.product'].browse()

        domain = [('blink_product_id', '=', blink_product_id or mapping_value)]
        if tracker:
            domain.append(('tracker_id', '=', tracker.id))
        blink_product = self.env['blink.product'].sudo().search(domain, limit=1)

        quantity = self._coerce_float(item.get('quantity'), 1.0)
        unit_price = self._coerce_float(item.get('unit_price'), self._coerce_float(item.get('item_price')))
        values = {
            'tracker_id': tracker.id if tracker else False,
            'name': item.get('name') or item.get('details') or (product.display_name if product else _('Unknown Product')),
            'blink_product_id': blink_product_id or mapping_value,
            'mapping_value': mapping_value or '',
            'odoo_product_id': product.id if product else False,
            'quantity': quantity,
            'unit_price': unit_price,
            'total_price': quantity * unit_price,
        }
        if blink_product:
            blink_product.write(values)
            return blink_product
        return self.env['blink.product'].sudo().create(values)

    def _get_or_create_customer(self, tracker, data):
        customer_name = data.get('customer_name') or data.get('customer') or _('Blink Customer')
        customer_phone = data.get('customer_phone') or data.get('phone') or ''
        customer_address = data.get('customer_address_description') or data.get('customer_address') or ''

        blink_customer = self.env['blink.customer'].sudo().search([
            ('tracker_id', '=', tracker.id if tracker else False),
            ('name', '=', customer_name),
            ('contact', '=', customer_phone),
        ], limit=1)
        if not blink_customer:
            blink_customer = self.env['blink.customer'].sudo().create({
                'tracker_id': tracker.id if tracker else False,
                'name': customer_name,
                'contact': customer_phone,
                'address': customer_address,
            })

        Partner = self.env['res.partner'].sudo()
        partner = Partner.browse()
        if customer_phone:
            partner = Partner.search([('phone', '=', customer_phone)], limit=1)
        if not partner and data.get('customer_email'):
            partner = Partner.search([('email', '=', data.get('customer_email'))], limit=1)
        if not partner:
            partner = Partner.search([('name', '=', customer_name)], limit=1)
        if not partner:
            partner = Partner.create({
                'name': customer_name,
                'phone': customer_phone,
                'email': data.get('customer_email') or '',
                'street': customer_address,
                'city': data.get('area_name') or '',
            })
        return partner, blink_customer

    def _get_or_create_sales_channel(self, channel_name):
        channel_name = channel_name or _('Blink')
        SalesChannel = self.env['blink.sales.channel'].sudo()
        channel = SalesChannel.search([('name', '=', channel_name)], limit=1)
        if channel:
            return channel
        return SalesChannel.create({'name': channel_name})

    def _prepare_order_lines_from_blink(self, data, tracker=False):
        order_lines = []
        missing_products = []

        for item in self._iter_order_items(data):
            product_name = (item.get('name') or (item.get('details') or '').split('~')[0] or _('Unknown Product')).strip()
            quantity = self._coerce_float(item.get('quantity'), 1.0)
            price_unit = self._coerce_float(item.get('item_price'), self._coerce_float(item.get('unit_price')))

            product, mapping_value = self._find_product_for_blink_item(item)
            self._record_blink_product(tracker, item, product=product, mapping_value=mapping_value)
            if not product:
                missing_products.append(product_name)
                continue

            order_lines.append((0, 0, {
                'product_id': product.id,
                'product_uom_qty': quantity,
                'qty_delivered': quantity,
                'price_unit': price_unit,
                'product_uom': product.uom_id.id,
                'name': product_name,
            }))

            for option in self._iter_options(item):
                option_name = (option.get('name') or '').strip()
                option_quantity = self._coerce_float(option.get('quantity'), 1.0) * quantity
                option_price = self._coerce_float(option.get('unit_price'), self._coerce_float(option.get('item_price')))
                if not option_name:
                    continue
                if option_name == product_name and not option_price and not option.get('modifier_option_id'):
                    continue

                option_product, option_mapping_value = self._find_product_for_blink_item(option, is_option=True)
                self._record_blink_product(
                    tracker,
                    option,
                    product=option_product,
                    mapping_value=option_mapping_value,
                    is_option=True,
                )
                if not option_product:
                    missing_products.append(option_name)
                    continue

                order_lines.append((0, 0, {
                    'product_id': option_product.id,
                    'product_uom_qty': option_quantity,
                    'qty_delivered': option_quantity,
                    'price_unit': option_price,
                    'product_uom': option_product.uom_id.id,
                    'name': option_name,
                }))

        delivery_charges = self._coerce_float(data.get('delivery_charges'))
        if delivery_charges:
            delivery_product = self._get_config_record('product.product', 'blink_integration.delivery_product_id')
            if not delivery_product and self._auto_create_service_products():
                delivery_product = self._get_or_create_service_product('BLINK_DELIVERY', _('Blink Delivery Charges'))
            if delivery_product:
                order_lines.append((0, 0, {
                    'product_id': delivery_product.id,
                    'product_uom_qty': 1,
                    'qty_delivered': 1,
                    'price_unit': delivery_charges,
                    'product_uom': delivery_product.uom_id.id,
                    'name': delivery_product.display_name,
                }))
            else:
                missing_products.append(_('Delivery Charges Product'))

        promo_discount = self._coerce_float(data.get('promo_discount'))
        if promo_discount:
            promo_code = data.get('promo_code') or _('Blink Discount')
            discount_product = self._get_config_record('product.product', 'blink_integration.discount_product_id')
            if not discount_product and self._auto_create_service_products():
                discount_product = self._get_or_create_service_product('BLINK_DISCOUNT', _('Blink Discount'))
            if discount_product:
                order_lines.append((0, 0, {
                    'product_id': discount_product.id,
                    'product_uom_qty': 1,
                    'price_unit': -abs(promo_discount),
                    'product_uom': discount_product.uom_id.id,
                    'name': _('Discount: %s') % promo_code,
                }))
            else:
                missing_products.append(_('Discount Product'))

        return order_lines, missing_products

    def _parse_blink_order_date(self, data):
        date_value = data.get('ordertime') or data.get('order_time') or data.get('created_at')
        if not date_value:
            return False
        try:
            return fields.Datetime.to_datetime(date_value)
        except Exception:
            return False

    def _blink_order_in_datetime_range(self, data, date_from=False, date_to=False):
        order_date = self._parse_blink_order_date(data)
        if not order_date:
            return True
        if date_from and order_date < date_from:
            return False
        if date_to and order_date > date_to:
            return False
        return True

    def _create_sale_order_from_blink(self, data, tracker=False, company=False, confirm=True):
        company = company or self.env.company
        blink_order_id = self._blink_order_id(data)
        if not blink_order_id:
            raise UserError(_("Blink order payload does not include a Blink order ID."))

        existing_order = self.env['sale.order'].sudo().search([('blink_order_id', '=', blink_order_id)], limit=1)
        if existing_order:
            return existing_order, [], existing_order.sales_channel_id

        partner, _blink_customer = self._get_or_create_customer(tracker, data)
        sales_channel = self._get_or_create_sales_channel(data.get('channel') or data.get('sales_channel'))
        order_lines, missing_products = self._prepare_order_lines_from_blink(data, tracker=tracker)
        if not order_lines:
            return False, missing_products, sales_channel

        payment_method = self._normalize_payment_method(data.get('payment_method'))
        order_type = self._normalize_order_type(data.get('type') or data.get('delivery_type'))
        blink_status = str(self._blink_status_code(data.get('status')))
        order_key = data.get('order_key') or data.get('unique_code') or ''
        order_date = self._parse_blink_order_date(data)

        values = {
            'partner_id': partner.id,
            'company_id': company.id,
            'blink_order_id': blink_order_id,
            'note': _("Blink Order: %s | Payment: %s") % (order_key, data.get('payment_method') or ''),
            'order_line': order_lines,
            'sales_channel_id': sales_channel.id,
            'is_blink_order': True,
            'payment_method': payment_method,
            'order_type': order_type,
            'blink_order_status': blink_status if blink_status in ('0', '1', '2', '3', '4', '6') else '0',
            'blink_order_key': order_key,
        }
        if order_date:
            values['blink_order_date'] = order_date

        sale_order = self.env['sale.order'].sudo().with_company(company).create(values)
        if not sale_order.name.startswith('Blink_'):
            sale_order.name = "Blink_%s" % sale_order.name

        if confirm and sale_order.state not in ('sale', 'done'):
            sale_order.action_confirm()

        return sale_order, missing_products, sales_channel

    def _create_order_log(self, data, tracker=False, fetched_type='webhook', status='failed', remarks=False):
        blink_order_id = self._blink_order_id(data)
        order_log = self.env['blink.order.log'].sudo().create({
            'tracker_id': tracker.id if tracker else False,
            'response': json.dumps(data),
            'blink_id': blink_order_id,
            'branch_id': str(data.get('blink_branch_id') or ''),
            'status': status,
            'remarks': remarks or _('Processing started'),
            'fetched_type': fetched_type,
        })
        bind_blink_order_log(order_log)
        return order_log

    def _update_order_log(self, order_log, status, remarks, **values):
        if not order_log:
            return order_log
        bind_blink_order_log(order_log)
        values.update({
            'status': status,
            'remarks': remarks,
        })
        order_log.sudo().write(values)
        return order_log

    def _update_or_create_order_log(self, blink_order_id, values, data=None, fetched_type='api'):
        log = self.env['blink.order.log'].sudo().search([('blink_id', '=', str(blink_order_id))], limit=1)
        if log:
            bind_blink_order_log(log)
            if values.get('remarks') and log.remarks:
                values = dict(values, remarks="%s | %s" % (log.remarks, values['remarks']))
            log.write(values)
            return log

        create_values = {
            'blink_id': str(blink_order_id),
            'fetched_type': fetched_type,
            'response': json.dumps(data or {}),
        }
        create_values.update(values)
        if not create_values.get('tracker_id'):
            tracker = self._get_or_create_tracker()
            create_values['tracker_id'] = tracker.id
        log = self.env['blink.order.log'].sudo().create(create_values)
        bind_blink_order_log(log)
        return log

    def _fetch_blink_order_detail(self, auth_headers, blink_order_id):
        for endpoint in ('/interface/v1/getOrderDetail', '/interface/v1/getOrder'):
            response = requests.get(
                self._blink_endpoint(endpoint),
                headers=auth_headers,
                params={'order_id': blink_order_id},
                timeout=30,
            )
            if response.status_code not in (200, 201):
                continue
            body = response.json()
            data = body.get('data', body) if isinstance(body, dict) else body
            if data and (self._iter_order_items(data) or self._blink_order_id(data)):
                if not self._blink_order_id(data):
                    data['blink_order_id'] = blink_order_id
                return data
        raise UserError(_("Could not fetch Blink order %s.") % blink_order_id)

    def _fetch_blink_order_summaries(self, auth_headers, date_from=False, date_to=False, page_limit=False, max_orders=False):
        page_limit = page_limit or self._refetch_page_limit()
        max_orders = max_orders or self._refetch_max_orders()
        summaries = []
        seen = set()

        for page in range(1, page_limit + 1):
            response = requests.get(
                self._blink_endpoint('/interface/v1/getOrderList'),
                headers=auth_headers,
                params={'page': page},
                timeout=30,
            )
            if response.status_code not in (200, 201):
                raise UserError(_("Blink order list fetch failed (HTTP %s): %s") % (response.status_code, response.text))

            body = response.json()
            if isinstance(body, dict):
                page_orders = body.get('data') or []
                pagination = body.get('pagination') or {}
            elif isinstance(body, list):
                page_orders = body
                pagination = {}
            else:
                page_orders = []
                pagination = {}

            for summary in page_orders:
                if not isinstance(summary, dict):
                    continue
                blink_order_id = self._blink_order_id(summary)
                if not blink_order_id or blink_order_id in seen:
                    continue
                if not self._blink_order_in_datetime_range(summary, date_from=date_from, date_to=date_to):
                    continue
                seen.add(blink_order_id)
                summaries.append(summary)
                if len(summaries) >= max_orders:
                    return summaries

            if pagination and not pagination.get('has_more') and page >= int(pagination.get('last_page') or page):
                break

        return summaries

    def _sync_blink_order_ids(self, blink_order_ids, tracker=False, explicit=False, date_from=False, date_to=False, source='manual'):
        stats = {
            'created': [],
            'updated': [],
            'skipped': [],
            'failed': [],
        }
        terminal_statuses = ('success', 'delivered', 'dispatched', 'cancelled')
        default_tracker = tracker
        headers_by_tracker = {}
        used_tracker_ids = set()

        def get_tracker_headers(active_tracker):
            if not active_tracker:
                raise UserError(_("No Blink tracker is configured."))
            if active_tracker.id:
                used_tracker_ids.add(active_tracker.id)
            cache_key = active_tracker.id or 0
            if cache_key not in headers_by_tracker:
                token = active_tracker._blink_login(username=active_tracker.username, password=active_tracker.password)
                headers_by_tracker[cache_key] = active_tracker._blink_headers(token)
            return headers_by_tracker[cache_key]

        for blink_order_id in list(dict.fromkeys(str(order_id).strip() for order_id in blink_order_ids if str(order_id).strip())):
            with blink_order_log_capture(self.env):
                active_tracker = default_tracker
                try:
                    _logger.info("Starting Blink order re-fetch for %s from %s.", blink_order_id, source)
                    existing_order = self.env['sale.order'].sudo().search([
                        ('blink_order_id', '=', blink_order_id),
                    ], limit=1)
                    existing_log = self.env['blink.order.log'].sudo().search([
                        ('blink_id', '=', blink_order_id),
                    ], limit=1)
                    if existing_log:
                        bind_blink_order_log(existing_log)
                    active_tracker = tracker or existing_log.tracker_id or default_tracker
                    if not active_tracker:
                        default_tracker = self._get_or_create_tracker()
                        active_tracker = default_tracker
                    headers = get_tracker_headers(active_tracker)

                    if (
                        not explicit
                        and self._refetch_skip_terminal_logs()
                        and existing_log
                        and existing_log.status in terminal_statuses
                        and existing_order
                    ):
                        _logger.info("Skipping Blink order %s because it is already completed in Odoo.", blink_order_id)
                        stats['skipped'].append((blink_order_id, _("Already completed in Odoo.")))
                        continue

                    existing_action = self._refetch_existing_order_action()
                    if existing_order and existing_action == 'skip':
                        _logger.info("Skipping Blink order %s because sale order %s already exists.", blink_order_id, existing_order.name)
                        stats['skipped'].append((blink_order_id, _("Sale Order already exists: %s") % existing_order.name))
                        continue

                    order_data = active_tracker._fetch_blink_order_detail(headers, blink_order_id)
                    if not self._blink_order_in_datetime_range(order_data, date_from=date_from, date_to=date_to):
                        _logger.info("Skipping Blink order %s because it is outside the selected date range.", blink_order_id)
                        stats['skipped'].append((blink_order_id, _("Outside selected date range.")))
                        continue

                    status_code = active_tracker._blink_status_code(order_data.get('status'))
                    event = active_tracker._blink_event_from_status(order_data.get('status'))
                    _logger.info("Blink order %s fetched with status %s mapped to event %s.", blink_order_id, status_code, event)

                    if existing_order:
                        status_value = str(status_code)
                        if status_value in ('0', '1', '2', '3', '4', '6'):
                            existing_order.sudo().write({'blink_order_status': status_value})
                            _logger.info("Updated existing sale order %s Blink status to %s.", existing_order.name, status_value)
                        automation_result = {}
                        if existing_action == 'documents':
                            automation_result = active_tracker._run_document_automation(existing_order, event)

                        log = active_tracker._update_or_create_order_log(blink_order_id, {
                            'tracker_id': active_tracker.id,
                            'order_id': str(existing_order.id),
                            'order_name': existing_order.name,
                            'status': 'success',
                            'remarks': _('Re-fetched from Blink; existing Sale Order refreshed.'),
                            'payment_method': existing_order.payment_method,
                            'sales_channel_id': existing_order.sales_channel_id.id,
                            'order_type': existing_order.order_type,
                            'response': json.dumps(order_data),
                        }, data=order_data)
                        stats['updated'].append((blink_order_id, existing_order.name, log.id, automation_result))
                        continue

                    if not self._refetch_create_missing_orders():
                        log = active_tracker._update_or_create_order_log(blink_order_id, {
                            'tracker_id': active_tracker.id,
                            'status': 'partial',
                            'remarks': _('Fetched from Blink. Missing order creation is disabled in settings.'),
                            'payment_method': active_tracker._normalize_payment_method(order_data.get('payment_method')),
                            'order_type': active_tracker._normalize_order_type(order_data.get('type') or order_data.get('delivery_type')),
                            'response': json.dumps(order_data),
                        }, data=order_data)
                        _logger.info("Blink order %s logged only because missing order creation is disabled.", blink_order_id)
                        stats['skipped'].append((blink_order_id, _("Creation disabled by settings."), log.id))
                        continue

                    if not active_tracker._should_create_sale_order(order_data, event):
                        log = active_tracker._update_or_create_order_log(blink_order_id, {
                            'tracker_id': active_tracker.id,
                            'status': 'partial',
                            'remarks': _('Fetched from Blink. Sale Order creation skipped by current automation settings.'),
                            'payment_method': active_tracker._normalize_payment_method(order_data.get('payment_method')),
                            'order_type': active_tracker._normalize_order_type(order_data.get('type') or order_data.get('delivery_type')),
                            'response': json.dumps(order_data),
                        }, data=order_data)
                        _logger.info("Blink order %s is not ready for sale order creation by current settings.", blink_order_id)
                        stats['skipped'].append((blink_order_id, _("Not ready for Sale Order creation by settings."), log.id))
                        continue

                    sale_order, missing_products, sales_channel = active_tracker._create_sale_order_from_blink(
                        order_data,
                        tracker=active_tracker,
                        company=self.env.company,
                        confirm=active_tracker._should_confirm_sale_order(event),
                    )
                    if not sale_order:
                        message = _('No matching Odoo products found: %s') % ', '.join(missing_products)
                        active_tracker._update_or_create_order_log(blink_order_id, {
                            'tracker_id': active_tracker.id,
                            'status': 'failed',
                            'remarks': message,
                            'response': json.dumps(order_data),
                        }, data=order_data)
                        _logger.error("Blink order %s failed because no matching products were found: %s", blink_order_id, ', '.join(missing_products))
                        stats['failed'].append((blink_order_id, message))
                        continue

                    automation_result = active_tracker._run_document_automation(sale_order, event)
                    status = 'partial' if missing_products else 'success'
                    remarks = _('Re-fetched from Blink; Sale Order created.')
                    if missing_products:
                        remarks += _(' Missing products skipped: %s') % ', '.join(missing_products)
                    log = active_tracker._update_or_create_order_log(blink_order_id, {
                        'tracker_id': active_tracker.id,
                        'order_id': str(sale_order.id),
                        'order_name': sale_order.name,
                        'status': status,
                        'remarks': remarks,
                        'payment_method': sale_order.payment_method,
                        'sales_channel_id': sales_channel.id if sales_channel else False,
                        'order_type': sale_order.order_type,
                        'response': json.dumps(order_data),
                    }, data=order_data)
                    _logger.info("Blink order %s re-fetch completed with sale order %s.", blink_order_id, sale_order.name)
                    stats['created'].append((blink_order_id, sale_order.name, log.id, automation_result))

                except Exception as error:
                    _logger.exception("Failed to re-fetch Blink order %s", blink_order_id)
                    error_tracker = active_tracker or default_tracker or self._get_or_create_tracker()
                    error_tracker._update_or_create_order_log(blink_order_id, {
                        'tracker_id': error_tracker.id,
                        'status': 'failed',
                        'remarks': str(error),
                    })
                    stats['failed'].append((blink_order_id, str(error)))
        if used_tracker_ids:
            self.env['blink.tracker'].sudo().browse(list(used_tracker_ids)).write({'last_fetched': fields.Datetime.now()})
        return stats

    def _sync_blink_orders_from_range(self, date_from=False, date_to=False, tracker=False, explicit=False, source='manual'):
        tracker = tracker or self._get_or_create_tracker()
        token = tracker._blink_login(username=tracker.username, password=tracker.password)
        headers = tracker._blink_headers(token)
        summaries = tracker._fetch_blink_order_summaries(
            headers,
            date_from=date_from,
            date_to=date_to,
            page_limit=tracker._refetch_page_limit(),
            max_orders=tracker._refetch_max_orders(),
        )
        blink_order_ids = [tracker._blink_order_id(summary) for summary in summaries if tracker._blink_order_id(summary)]
        return tracker._sync_blink_order_ids(
            blink_order_ids,
            tracker=tracker,
            explicit=explicit,
            date_from=date_from,
            date_to=date_to,
            source=source,
        )

    def _auto_catchup_enabled(self):
        return self._get_config_bool('blink_integration.auto_catchup_enabled', default=False)

    def _auto_catchup_lookback_hours(self):
        return max(self._get_config_int('blink_integration.auto_catchup_lookback_hours', default=24), 1)

    def _cron_auto_catchup_blink_orders(self):
        if not self._auto_catchup_enabled():
            return False
        date_to = fields.Datetime.now()
        date_from = fields.Datetime.subtract(date_to, hours=self._auto_catchup_lookback_hours())
        tracker = self._get_or_create_tracker()
        return tracker._sync_blink_orders_from_range(date_from=date_from, date_to=date_to, tracker=tracker, source='scheduled')

    def action_fetch_blink_orders(self):
        for tracker in self:
            token = tracker._blink_login(username=tracker.username, password=tracker.password)
            headers = tracker._blink_headers(token)
            response = requests.get(
                tracker._blink_endpoint('/interface/v1/getOrderList'),
                headers=headers,
                params={'page': 1},
                timeout=30,
            )
            if response.status_code not in (200, 201):
                raise UserError(_("Blink order list fetch failed (HTTP %s): %s") % (response.status_code, response.text))

            body = response.json()
            orders = body.get('data', body if isinstance(body, list) else []) if isinstance(body, (dict, list)) else []
            processed = 0
            failed = 0

            for summary in orders:
                blink_order_id = self._blink_order_id(summary)
                if not blink_order_id:
                    continue
                with blink_order_log_capture(self.env):
                    try:
                        _logger.info("Starting Blink order fetch for %s from tracker %s.", blink_order_id, tracker.id)
                        existing_log = self.env['blink.order.log'].sudo().search([
                            ('blink_id', '=', blink_order_id),
                        ], limit=1)
                        if existing_log:
                            bind_blink_order_log(existing_log)
                        order_data = tracker._fetch_blink_order_detail(headers, blink_order_id)
                        event = tracker._blink_event_from_status(order_data.get('status'))
                        if not tracker._should_create_sale_order(order_data, event):
                            tracker._update_or_create_order_log(blink_order_id, {
                                'tracker_id': tracker.id,
                                'status': 'partial',
                                'remarks': _("Fetched from Blink. Sale Order creation skipped by configuration."),
                                'payment_method': tracker._normalize_payment_method(order_data.get('payment_method')),
                                'order_type': tracker._normalize_order_type(order_data.get('type') or order_data.get('delivery_type')),
                                'response': json.dumps(order_data),
                            }, data=order_data)
                            _logger.info("Blink order %s logged; sale order creation skipped by configuration.", blink_order_id)
                            processed += 1
                            continue

                        sale_order, missing, sales_channel = tracker._create_sale_order_from_blink(
                            order_data,
                            tracker=tracker,
                            confirm=tracker._should_confirm_sale_order(event),
                        )
                        status = 'partial' if missing else 'success'
                        remarks = _("Fetched from Blink. Missing products: %s") % ', '.join(missing) if missing else _("Fetched from Blink.")
                        if not sale_order:
                            status = 'failed'
                            remarks = _("No matching Odoo products found.")
                            _logger.error("Blink order %s failed because no matching products were found.", blink_order_id)
                        else:
                            tracker._run_document_automation(sale_order, event)
                            _logger.info("Blink order %s created or refreshed sale order %s.", blink_order_id, sale_order.name)
                        tracker._update_or_create_order_log(blink_order_id, {
                            'tracker_id': tracker.id,
                            'order_id': str(sale_order.id) if sale_order else '',
                            'order_name': sale_order.name if sale_order else '',
                            'status': status,
                            'remarks': remarks,
                            'payment_method': tracker._normalize_payment_method(order_data.get('payment_method')),
                            'sales_channel_id': sales_channel.id if sales_channel else False,
                            'order_type': tracker._normalize_order_type(order_data.get('type') or order_data.get('delivery_type')),
                            'response': json.dumps(order_data),
                        }, data=order_data)
                        processed += 1
                    except Exception as error:
                        failed += 1
                        _logger.exception("Failed to process Blink order %s", blink_order_id)
                        tracker._update_or_create_order_log(blink_order_id, {
                            'tracker_id': tracker.id,
                            'status': 'failed',
                            'remarks': str(error),
                        }, data=summary)

            tracker.last_fetched = fields.Datetime.now()
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Blink Orders'),
                    'message': _('Processed %(processed)s order(s), %(failed)s failed.') % {
                        'processed': processed,
                        'failed': failed,
                    },
                    'type': 'success' if not failed else 'warning',
                    'sticky': False,
                },
            }

    def action_open_refetch_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Re-fetch Blink Orders'),
            'res_model': 'blink.refetch.wizard',
            'view_mode': 'form',
            'target': 'new',
        }

    def action_refetch_failed_logs(self):
        self.ensure_one()
        logs = self.env['blink.order.log'].sudo().search([
            ('tracker_id', '=', self.id),
            ('blink_id', '!=', False),
            ('status', 'in', ('failed', 'partial')),
        ], order='date desc', limit=self._refetch_max_orders())
        if not logs:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Blink Re-fetch'),
                    'message': _('No failed or partial tracker logs were found to retry.'),
                    'type': 'warning',
                    'sticky': False,
                },
            }

        stats = self._sync_blink_order_ids(logs.mapped('blink_id'), tracker=self, source='tracker_logs')
        processed = len(stats.get('created', [])) + len(stats.get('updated', [])) + len(stats.get('skipped', []))
        failed = len(stats.get('failed', []))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Blink Re-fetch'),
                'message': _('Retried %(total)s tracker log(s): %(processed)s processed, %(failed)s failed.') % {
                    'total': len(logs),
                    'processed': processed,
                    'failed': failed,
                },
                'type': 'success' if not failed else 'warning',
                'sticky': bool(failed),
            },
        }

    def _validate_sale_delivery(self, sale_order):
        try:
            pickings = sale_order.picking_ids.filtered(lambda picking: picking.state not in ('done', 'cancel'))
            for picking in pickings:
                picking.action_assign()
                for move in picking.move_ids_without_package.filtered(lambda stock_move: stock_move.state not in ('done', 'cancel')):
                    if float_compare(
                        move.quantity,
                        move.product_uom_qty,
                        precision_rounding=move.product_uom.rounding,
                    ) != 0:
                        move.quantity = move.product_uom_qty
                result = picking.with_context(skip_immediate=True, skip_backorder=True, skip_sms=True).button_validate()
                if isinstance(result, dict) and result.get('res_model'):
                    wizard = self.env[result['res_model']].with_context(result.get('context', {})).create({})
                    if hasattr(wizard, 'process'):
                        wizard.process()
                    elif hasattr(wizard, 'process_cancel_backorder'):
                        wizard.process_cancel_backorder()
            return True
        except Exception:
            _logger.exception("Delivery validation failed for %s", sale_order.name)
            return False

    def _get_payment_journal_by_blink_method(self, payment_method, company):
        journal_type = 'cash' if payment_method == 'Cash' else 'bank'
        flag_field = 'blink_cash_journal' if payment_method == 'Cash' else 'blink_bank_journal'
        Journal = self.env['account.journal'].sudo().with_company(company)
        journal = Journal.search([
            (flag_field, '=', True),
            ('company_id', '=', company.id),
        ], limit=1)
        if journal:
            return journal
        return Journal.search([
            ('type', '=', journal_type),
            ('company_id', '=', company.id),
        ], limit=1)

    def _ensure_invoice(self, sale_order):
        invoice = sale_order.invoice_ids.filtered(lambda move: move.state != 'cancel')[:1]
        if not invoice:
            invoice = sale_order._create_invoices()[:1]
        if invoice and invoice.state != 'posted':
            invoice.action_post()
        return invoice

    def _register_invoice_payment(self, sale_order, invoice=False):
        invoice = invoice or sale_order.invoice_ids.filtered(lambda move: move.state != 'cancel')[:1]
        if not invoice or invoice.payment_state == 'paid' or invoice.amount_residual <= 0:
            return invoice

        journal = self._get_payment_journal_by_blink_method(sale_order.payment_method or 'Cash', sale_order.company_id)
        if not journal:
            _logger.warning("No Blink payment journal found for %s in %s.", sale_order.payment_method, sale_order.company_id.display_name)
            return invoice

        payment_method_line = self.env['account.payment.method.line'].sudo().with_company(sale_order.company_id).search([
            ('journal_id', '=', journal.id),
            ('payment_type', '=', 'inbound'),
        ], limit=1)
        if not payment_method_line:
            payment_method = self.env['account.payment.method'].sudo().with_company(sale_order.company_id).search([
                ('code', '=', 'manual'),
            ], limit=1)
            if not payment_method:
                return invoice
            payment_method_line = self.env['account.payment.method.line'].sudo().with_company(sale_order.company_id).create({
                'journal_id': journal.id,
                'name': journal.name,
                'payment_method_id': payment_method.id,
                'payment_type': 'inbound',
            })

        payment_register = self.env['account.payment.register'].sudo().with_company(sale_order.company_id).with_context(
            active_model='account.move',
            active_ids=invoice.ids,
            company_id=sale_order.company_id.id,
        ).create({
            'journal_id': journal.id,
            'payment_method_line_id': payment_method_line.id,
            'amount': invoice.amount_residual,
        })
        payment_register.action_create_payments()
        return invoice

    def _create_invoice_and_payment(self, sale_order, create_payment=True):
        invoice = self._ensure_invoice(sale_order)
        if create_payment:
            self._register_invoice_payment(sale_order, invoice=invoice)
        return invoice

    def _run_document_automation(self, sale_order, event):
        """Run configured stock/account automation for a Blink event."""
        if not sale_order:
            return {
                'delivery_validated': False,
                'invoice': False,
                'payment_processed': False,
            }

        result = {
            'delivery_validated': False,
            'invoice': False,
            'payment_processed': False,
        }
        if sale_order.state not in ('sale', 'done'):
            _logger.info(
                "Skipping Blink document automation for %s because the sale order is not confirmed.",
                sale_order.name,
            )
            return result

        delivery_timing = self._delivery_validation_timing()
        if delivery_timing != 'never' and self._blink_event_reached(event, delivery_timing):
            result['delivery_validated'] = self._validate_sale_delivery(sale_order)

        invoice = False
        invoice_timing = self._invoice_timing()
        payment_timing = self._payment_timing()

        if invoice_timing != 'never' and self._blink_event_reached(event, invoice_timing):
            invoice = self._ensure_invoice(sale_order)
            result['invoice'] = invoice
            if payment_timing == 'with_invoice':
                self._register_invoice_payment(sale_order, invoice=invoice)
                result['payment_processed'] = True

        if payment_timing not in ('never', 'with_invoice') and self._blink_event_reached(event, payment_timing):
            invoice = invoice or self._ensure_invoice(sale_order)
            result['invoice'] = invoice
            self._register_invoice_payment(sale_order, invoice=invoice)
            result['payment_processed'] = True

        return result

    def _return_deliveries(self, sale_order):
        return_location = self._get_config_record('stock.location', 'blink_integration.return_location_id')
        if not return_location:
            _logger.info("Blink cancellation return location is not configured; skipping return creation.")
            return False

        returned = False
        for picking in sale_order.picking_ids.filtered(lambda picking: picking.state == 'done'):
            moves = []
            for move in picking.move_ids.filtered(lambda stock_move: stock_move.state == 'done' and stock_move.product_uom_qty > 0):
                moves.append((0, 0, {
                    'product_id': move.product_id.id,
                    'quantity': move.product_uom_qty,
                    'move_id': move.id,
                    'uom_id': move.product_uom.id,
                }))
            if not moves:
                continue

            return_wizard = self.env['stock.return.picking'].with_context(
                active_id=picking.id,
                active_ids=picking.ids,
            ).create({
                'picking_id': picking.id,
                'product_return_moves': moves,
            })
            if hasattr(return_wizard, 'create_returns'):
                result = return_wizard.create_returns()
                return_picking_id = result.get('res_id')
            elif hasattr(return_wizard, 'action_create_returns'):
                result = return_wizard.action_create_returns()
                return_picking_id = result.get('res_id')
            else:
                return_picking, _return_moves = return_wizard._create_returns()
                return_picking_id = return_picking.id

            return_picking = self.env['stock.picking'].browse(return_picking_id)
            if not return_picking:
                continue
            return_picking.write({'location_dest_id': return_location.id})
            return_picking.move_ids.write({'location_dest_id': return_location.id})
            return_picking.action_assign()
            return_picking.button_validate()
            returned = True
        return returned

    def action_sync_blink_order_status(self, sale_order, status, comment=''):
        if not sale_order.blink_order_id:
            return False
        token = self._blink_login()
        headers = self._blink_headers(token)
        response = requests.post(
            self._blink_endpoint('/interface/v1/syncOrderStatus'),
            json={
                'blink_order_id': sale_order.blink_order_id,
                'status': status,
                'comment': comment or '',
            },
            headers=headers,
            timeout=20,
        )
        if response.status_code not in (200, 201):
            raise UserError(_("Blink status update failed (HTTP %s): %s") % (response.status_code, response.text))
        return True
    
class BlinkOrderLog(models.Model):
    _name = 'blink.order.log'
    _description = 'Blink Order Log'

    tracker_id = fields.Many2one('blink.tracker', ondelete='cascade')
    order_id = fields.Char(string="Order ID", help="Related Odoo sale order reference, when one was created.")
    branch_id = fields.Char(string="Branch ID", help="Blink branch identifier received with the order.")
    fetched_type = fields.Selection([('api', 'API'), ('webhook', 'Webhook')], string="Fetched Type", help="Shows whether the order was processed by manual API fetch or by webhook.")
    order_name = fields.Char(string="Order Name")
    blink_id = fields.Char(string="Blink ID")
    status = fields.Selection([
        ('success', 'Success'),
        ('partial', 'Partial'),
        ('failed', 'Failed'),
        ('ready', 'Ready'),
        ('dispatched', 'Dispatched'),
        ('delivered', 'Delivered'),
        ('cancelled', 'Cancelled'),
    ], string="Status")
    remarks = fields.Char(string="Status Remarks", help="Short processing note or error message for this Blink order.")
    date = fields.Datetime(string="Date", default=fields.Datetime.now, help="Date and time this log entry was recorded.")
    response = fields.Text(string="Response", help="Raw Blink payload or response details kept for troubleshooting.")
    detail_log_ids = fields.One2many(
        'blink.order.log.line',
        'order_log_id',
        string="Processing Timeline",
        help="Every Blink logger message captured while this order was processed.",
    )
    detail_log_count = fields.Integer(string="Log Lines", compute='_compute_detail_log_count')

    payment_method = fields.Selection(
        [('Cash', 'Cash'), ('Bank', 'Bank'), ('Online', 'Online'), ('Card', 'Card')],
        string="Blink Payment Method",
        help="Payment method received from Blink and used for journal/payment automation.",
    )
    sales_channel_id = fields.Many2one(
        'blink.sales.channel', string="Sales Channel", help="Sales channel received from Blink, such as branch, marketplace, or ordering source."
    )
    order_type = fields.Selection(
        [('DELIVERY','Delivery'), ('PICK-UP','Pickup')],
        string="Order Type"
    )

    @api.depends('detail_log_ids')
    def _compute_detail_log_count(self):
        for log in self:
            log.detail_log_count = len(log.detail_log_ids)

    def action_refetch_order(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Re-fetch Blink Order'),
            'res_model': 'blink.refetch.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_fetch_mode': 'ids',
                'default_blink_order_ids': self.blink_id,
            },
        }

class BlinkCustomer(models.Model):
    _name = 'blink.customer'
    _description = 'Blink Customer'

    tracker_id = fields.Many2one('blink.tracker', ondelete='cascade')
    name = fields.Char(string="Customer Name")
    contact = fields.Char(string="Contact")
    address = fields.Char(string="Address")

class BlinkProduct(models.Model):
    _name = 'blink.product'
    _description = 'Blink Product'

    tracker_id = fields.Many2one('blink.tracker', ondelete='cascade')
    name = fields.Char(string="Product Name")
    blink_product_id = fields.Char(string="Blink Product ID")
    mapping_value = fields.Char(string="Matched Value")
    odoo_product_id = fields.Many2one('product.product', string="Odoo Product")
    quantity = fields.Float(string="Quantity")
    unit_price = fields.Float(string="Unit Price")
    total_price = fields.Float(string="Total Price")


class BlinkSalesChannel(models.Model):
    _name = 'blink.sales.channel'
    _description = 'Blink Sales Channel'

    name = fields.Char(
        string="Channel Name",
        required=True,
        help="Name of the Blink channel/source used for reporting orders and payments.",
    )
