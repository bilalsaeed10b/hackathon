import json
import logging
import os
import re

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

DEFAULT_GEMINI_BASE_URL = 'https://generativelanguage.googleapis.com/v1beta'
DEFAULT_GEMINI_MODEL = 'gemini-2.5-flash'

BLOCKED_COMMAND_MODELS = (
    'ai.test.assistant.run',
    'ai.test.assistant.record.ref',
    'ai.test.assistant.command.log',
    'ir.',
    'res.users',
    'res.groups',
)

SAFE_MODEL_METHODS = {
    'sale.order': {'action_confirm'},
    'purchase.order': {'button_confirm'},
    'mrp.production': {'action_confirm', 'button_mark_done', 'action_cancel'},
    'stock.picking': {'action_confirm', 'button_validate'},
}

OPEN_MODEL_ACTIONS = {
    'sale.order': {'name': 'Sales Orders', 'view_mode': 'list,form', 'search_fields': ('name', 'client_order_ref')},
    'purchase.order': {'name': 'Purchase Orders', 'view_mode': 'list,form', 'search_fields': ('name', 'partner_ref')},
    'mrp.production': {'name': 'Manufacturing Orders', 'view_mode': 'list,form', 'search_fields': ('name', 'origin')},
    'stock.picking': {'name': 'Transfers', 'view_mode': 'list,form', 'search_fields': ('name', 'origin')},
    'product.product': {'name': 'Products', 'view_mode': 'list,form', 'search_fields': ('name', 'default_code', 'barcode')},
    'product.template': {'name': 'Products', 'view_mode': 'list,form', 'search_fields': ('name', 'default_code', 'barcode')},
    'res.partner': {'name': 'Contacts', 'view_mode': 'list,form', 'search_fields': ('name', 'email', 'phone', 'mobile')},
    'account.move': {'name': 'Invoices / Bills', 'view_mode': 'list,form', 'search_fields': ('name', 'ref', 'payment_reference')},
    'account.payment': {'name': 'Payments', 'view_mode': 'list,form', 'search_fields': ('name', 'ref')},
    'crm.lead': {'name': 'CRM Pipeline', 'view_mode': 'kanban,list,form', 'search_fields': ('name', 'email_from', 'phone')},
}


class AiTestAssistantRun(models.Model):
    _name = 'ai.test.assistant.run'
    _description = 'AI Test Assistant Run'
    _order = 'create_date desc, id desc'

    name = fields.Char(default=lambda self: self._default_name(), copy=False, required=True)
    prompt = fields.Text(required=True)
    ui_context = fields.Text(string='Page Context', readonly=True, copy=False)
    user_id = fields.Many2one(
        'res.users',
        default=lambda self: self.env.user,
        readonly=True,
        required=True,
    )
    company_id = fields.Many2one(
        'res.company',
        default=lambda self: self.env.company,
        required=True,
        readonly=True,
    )
    state = fields.Selection([
        ('draft', 'Draft'),
        ('running', 'Running'),
        ('done', 'Done'),
        ('failed', 'Failed'),
    ], default='draft', readonly=True, copy=False)
    scenario_type = fields.Selection([
        ('unknown', 'Unknown'),
        ('generic', 'Generic Commands'),
        ('sales', 'Sales'),
        ('manufacturing', 'Manufacturing'),
    ], default='unknown', readonly=True, copy=False)
    planner = fields.Selection([
        ('local', 'Local Safe Planner'),
        ('gemini', 'Gemini Planner'),
        ('openai', 'Legacy OpenAI Planner'),
    ], default='local', readonly=True, required=True)
    ai_plan = fields.Text(readonly=True, copy=False)
    result_summary = fields.Text(readonly=True, copy=False)
    step_log = fields.Text(readonly=True, copy=False)
    error = fields.Text(readonly=True, copy=False)
    record_ref_ids = fields.One2many(
        'ai.test.assistant.record.ref',
        'run_id',
        string='Tracked Records',
        readonly=True,
    )
    command_log_ids = fields.One2many(
        'ai.test.assistant.command.log',
        'run_id',
        string='Command Logs',
        readonly=True,
    )
    record_count = fields.Integer(compute='_compute_record_count')

    @api.model
    def _default_name(self):
        return _('AI Test %s') % fields.Datetime.now()

    @api.depends('record_ref_ids')
    def _compute_record_count(self):
        for run in self:
            run.record_count = len(run.record_ref_ids)

    @api.model
    def run_from_prompt(self, prompt, ui_context=None):
        run = self.create({
            'prompt': prompt,
            'ui_context': json.dumps(ui_context or {}, indent=2),
            'user_id': self.env.user.id,
            'company_id': self.env.company.id,
        })
        return run._execute()

    def action_run(self):
        for run in self:
            run._execute()
        return True

    def action_cleanup_records(self):
        for run in self:
            run._cleanup_tracked_records()
        return True

    def _execute(self):
        self.ensure_one()
        steps = []
        self.command_log_ids.unlink()
        self.write({
            'state': 'running',
            'scenario_type': 'unknown',
            'ai_plan': False,
            'result_summary': False,
            'step_log': False,
            'error': False,
        })
        self._log_command('prompt', _('Received user prompt'), payload={
            'prompt': self.prompt,
            'ui_context': self._get_ui_context_dict(),
        })
        try:
            plan = self._build_assistant_plan(self.prompt)
            self._log_command('plan', _('Built assistant plan'), payload=plan)
            self.write({
                'scenario_type': plan.get('scenario_type') or 'unknown',
                'planner': plan.get('planner') or 'local',
                'ai_plan': json.dumps(plan, indent=2),
            })

            result = self._execute_assistant_plan(plan, steps)
            summary = result.get('summary') or ''
            self.write({
                'state': 'done',
                'result_summary': summary,
                'step_log': json.dumps(steps, indent=2),
            })
            return self._response_payload(
                ok=True,
                summary=summary,
                client_action=result.get('client_action'),
            )
        except Exception as error:
            _logger.exception('AI Test Assistant scenario failed')
            message = str(error)
            steps.append({
                'status': 'failed',
                'message': message,
            })
            self._log_command('error', _('Assistant run failed'), result={
                'error': message,
            }, status='failed')
            self.write({
                'state': 'failed',
                'error': message,
                'result_summary': message,
                'step_log': json.dumps(steps, indent=2),
            })
            return self._response_payload(ok=False, error=message)

    def _get_ui_context_dict(self):
        self.ensure_one()
        if not self.ui_context:
            return {}
        try:
            loaded = json.loads(self.ui_context)
            return loaded if isinstance(loaded, dict) else {}
        except ValueError:
            return {}

    def _is_current_context_prompt(self, prompt):
        text = ' '.join((prompt or '').lower().split())
        return any(phrase in text for phrase in (
            'where am i',
            'where i am',
            'where am i right now',
            'where i am rightnow',
            'current page',
            'what page',
            'which page',
        ))

    def _describe_current_context(self):
        context = self._get_ui_context_dict()
        title = context.get('title') or _('Unknown page')
        app = context.get('app') or ''
        breadcrumbs = context.get('breadcrumbs') or []
        href = context.get('href') or context.get('pathname') or ''
        pieces = []
        if app:
            pieces.append(_('App: %s') % app)
        if breadcrumbs:
            pieces.append(_('Breadcrumb: %s') % ' / '.join(breadcrumbs))
        pieces.append(_('Browser title: %s') % title)
        if href:
            pieces.append(_('URL: %s') % href)
        return _('You are currently on this Odoo screen: %s') % '; '.join(pieces)

    def _build_assistant_plan(self, prompt):
        if self._is_current_context_prompt(prompt):
            return {
                'intent': 'chat',
                'planner': 'local',
                'scenario_type': 'unknown',
                'response': self._describe_current_context(),
            }
        local_navigation_plan = self._build_local_navigation_plan(prompt)
        if local_navigation_plan:
            return local_navigation_plan
        if self._is_ai_enabled():
            try:
                return self._build_gemini_plan(prompt)
            except UserError:
                local_sales_plan = self._build_local_sales_plan(prompt)
                if local_sales_plan:
                    self._log_command(
                        'fallback',
                        _('Gemini was unavailable, using local sale-order creation fallback.'),
                        payload=local_sales_plan,
                        status='info',
                    )
                    return local_sales_plan
                raise
        local_sales_plan = self._build_local_sales_plan(prompt)
        if local_sales_plan:
            return local_sales_plan
        local_plan = self._build_plan(prompt)
        local_plan['intent'] = 'run_manufacturing_test'
        local_plan['planner'] = 'local'
        return local_plan

    def _execute_assistant_plan(self, plan, steps):
        intent = plan.get('intent')

        if intent == 'run_manufacturing_test':
            plan['scenario_type'] = 'manufacturing'
            result = self._run_manufacturing_plan(plan, steps)
            return {'summary': self._build_summary(result, steps, plan)}

        if intent == 'create_sale_order':
            plan['scenario_type'] = 'sales'
            result = self._run_sale_order_plan(plan, steps)
            return {
                'summary': result['summary'],
                'client_action': result['client_action'],
            }

        if intent == 'execute_odoo_commands':
            plan['scenario_type'] = 'generic'
            return self._run_odoo_commands_plan(plan, steps)

        if intent == 'open_model':
            record_query = plan.get('record_query') or plan.get('record_name')
            if record_query:
                action, message = self._build_open_record_action(plan.get('model'), record_query)
                steps.append({
                    'status': 'passed',
                    'message': message,
                    'intent': 'open_record',
                    'model': action['res_model'],
                    'record_query': record_query,
                    'res_id': action.get('res_id'),
                })
                return {
                    'summary': message,
                    'client_action': action,
                }
            action = self._build_open_model_action(plan.get('model'))
            message = plan.get('response') or _('Opening %s.') % action['name']
            steps.append({
                'status': 'passed',
                'message': message,
                'intent': intent,
                'model': action['res_model'],
            })
            return {
                'summary': message,
                'client_action': action,
            }

        if intent == 'open_record':
            action, message = self._build_open_record_action(
                plan.get('model'),
                plan.get('record_query') or plan.get('record_name'),
            )
            steps.append({
                'status': 'passed',
                'message': message,
                'intent': intent,
                'model': action['res_model'],
                'record_query': plan.get('record_query') or plan.get('record_name'),
                'res_id': action.get('res_id'),
            })
            return {
                'summary': message,
                'client_action': action,
            }

        if intent == 'chat':
            message = plan.get('response') or _('I am ready.')
            steps.append({
                'status': 'passed',
                'message': message,
                'intent': intent,
            })
            return {'summary': message}

        message = plan.get('response') or _(
            'I can help, but that request is not connected to a safe assistant action yet.'
        )
        raise UserError(message)

    def _is_ai_enabled(self):
        value = self.env['ir.config_parameter'].sudo().get_param(
            'ai_test_assistant.ai_enabled',
            default='True',
        )
        return str(value).lower() not in ('false', '0', 'no', 'off')

    def _get_gemini_config(self):
        icp = self.env['ir.config_parameter'].sudo()
        api_key = (
            icp.get_param('ai_test_assistant.google_api_key', default='')
            or icp.get_param('ai.google_key', default='')
            or os.environ.get('GOOGLE_API_KEY')
            or os.environ.get('ODOO_AI_GEMINI_TOKEN')
            or ''
        ).strip()
        model = (icp.get_param('ai_test_assistant.gemini_model', default=DEFAULT_GEMINI_MODEL) or DEFAULT_GEMINI_MODEL).strip()
        if not api_key:
            raise UserError(_(
                'Gemini is not configured yet. Add a Google AI API key in Settings > AI Test Assistant, then try again.'
            ))
        return {
            'api_key': api_key,
            'model': model,
        }

    def _build_gemini_plan(self, prompt):
        allowed_models = ', '.join('%s (%s)' % (model, info['name']) for model, info in OPEN_MODEL_ACTIONS.items())
        system_prompt = _(
            'You are an AI assistant embedded in Odoo for developers and QA.\n'
            'Understand the user request and return one JSON plan.\n'
            'Never claim that you executed something. Odoo executes only the returned safe plan.\n'
            'Available intents:\n'
            '- chat: answer the user briefly.\n'
            '- open_model: open one allowed Odoo model list/form. Allowed models: %(models)s.\n'
            '- open_record: open one specific existing allowed Odoo record by name/number. Use record_query for the exact name/number the user provided.\n'
            '- execute_odoo_commands: execute a safe sequence of ORM commands for creating/searching/updating/testing normal business records.\n'
            '- run_manufacturing_test: create a safe test manufacturing order, confirm it, and verify stock moves and work orders.\n'
            '- unsupported: explain why no safe action exists yet.\n'
            'For "open sale order", choose open_model with model sale.order.\n'
            'For "open sale order S00025" or "open s00025", choose open_record with model sale.order and record_query S00025.\n'
            'For "create a sale order", choose execute_odoo_commands. Do not confirm it unless the user explicitly says confirm.\n'
            'If the user omits details for a test/demo record, do not ask follow-up questions. Use safe defaults: customer_name "AI Test Customer", product_name "AI Test Sale Product", quantity 1, price_unit 100.\n'
            'Supported command actions are: search, create, find_or_create, write, call_method, assert_exists, assert_field, open.\n'
            'Use ref to name command results, e.g. "customer", "product", "order". Reference previous records with "$customer.id".\n'
            'For one2many create lines, pass a list of objects and the executor will convert them to Odoo commands.\n'
            'For Odoo 19 sale.order.line use product_uom_id, product_uom_qty, product_id, price_unit, name.\n'
            'Example sale order command plan: find_or_create res.partner as customer, find_or_create product.product as product, create sale.order as order with partner_id "$customer.id" and order_line [{"product_id":"$product.id","name":"AI Test Sale Product","product_uom_qty":1,"price_unit":100}], assert_exists target "order", open target "order".\n'
            'For manufacturing/MO/production-order test creation, choose run_manufacturing_test.\n'
            'If the user asks to delete, post payments, send emails, run Python, run SQL, or perform irreversible actions, choose unsupported.\n'
            'Return JSON only with these keys: intent, response, model, record_query, commands, order_name, customer_name, product_name, quantity, price_unit, confirm_order, complete_order.'
        ) % {'models': allowed_models}

        try:
            output_text = self._request_gemini_text(
                prompt=prompt,
                system_prompt=system_prompt,
                schema=self._gemini_plan_schema(),
            )
        except UserError:
            raise
        except Exception as error:
            raise UserError(_('Gemini planner request failed: %s') % error) from error

        if not output_text:
            raise UserError(_('Gemini did not return a usable plan.'))

        try:
            plan = json.loads(self._extract_json_text(output_text))
            if isinstance(plan, str):
                plan = json.loads(self._extract_json_text(plan))
        except ValueError as error:
            raise UserError(_('Gemini returned a plan that was not valid JSON: %s') % output_text[:500]) from error
        if not isinstance(plan, dict):
            raise UserError(_('Gemini returned an invalid plan type: %s') % type(plan).__name__)

        return self._normalize_ai_plan(plan, prompt)

    def _request_gemini_text(self, prompt, system_prompt='', schema=False, temperature=0.2, purpose='plan'):
        config = self._get_gemini_config()
        body = {
            'contents': [{
                'role': 'user',
                'parts': [{'text': prompt}],
            }],
            'generationConfig': {
                'temperature': temperature,
            },
        }
        if system_prompt:
            body['systemInstruction'] = {
                'parts': [{'text': system_prompt}],
            }
        if schema:
            body['generationConfig'].update({
                'responseMimeType': 'application/json',
                'responseJsonSchema': schema,
            })

        self._log_command('gemini_request', _('Calling Gemini for %s') % purpose, payload={
            'model': config['model'],
            'purpose': purpose,
            'has_schema': bool(schema),
            'temperature': temperature,
            'prompt': prompt,
            'system_prompt': system_prompt,
        })
        try:
            response = requests.post(
                '%s/models/%s:generateContent' % (DEFAULT_GEMINI_BASE_URL, config['model']),
                headers={
                    'Content-Type': 'application/json',
                    'x-goog-api-key': config['api_key'],
                },
                json=body,
                timeout=45,
            )
        except requests.exceptions.RequestException as error:
            self._log_command('gemini_response', _('Gemini connection failed'), result={
                'error': str(error),
            }, status='failed')
            raise UserError(_('Could not connect to Gemini: %s') % error) from error

        if response.status_code >= 400:
            self._log_command('gemini_response', _('Gemini HTTP request failed'), result={
                'status_code': response.status_code,
                'body': response.text[:2000],
            }, status='failed')
            raise UserError(_('Gemini request failed (HTTP %s): %s') % (response.status_code, response.text[:500]))

        try:
            payload = response.json()
        except ValueError as error:
            self._log_command('gemini_response', _('Gemini returned invalid JSON'), result={
                'body': response.text[:2000],
            }, status='failed')
            raise UserError(_('Gemini returned a non-JSON response.')) from error

        output_text = self._extract_gemini_output_text(payload)
        self._log_command('gemini_response', _('Received Gemini response'), result={
            'text': output_text,
            'candidate_count': len(payload.get('candidates') or []),
        })
        return output_text

    def _gemini_plan_schema(self):
        return {
            'type': 'object',
            'properties': {
                'intent': {
                    'type': 'string',
                    'enum': ['chat', 'open_model', 'open_record', 'execute_odoo_commands', 'create_sale_order', 'run_manufacturing_test', 'unsupported'],
                },
                'response': {'type': 'string'},
                'model': {'type': 'string'},
                'record_query': {'type': 'string'},
                'commands': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'action': {'type': 'string'},
                            'ref': {'type': 'string'},
                            'model': {'type': 'string'},
                            'domain': {'type': 'array'},
                            'values': {'type': 'object'},
                            'limit': {'type': 'number'},
                            'method': {'type': 'string'},
                            'args': {'type': 'array'},
                            'kwargs': {'type': 'object'},
                            'target': {'type': 'string'},
                            'field': {'type': 'string'},
                            'operator': {'type': 'string'},
                            'expected': {'type': 'string'},
                            'message': {'type': 'string'},
                        },
                    },
                },
                'order_name': {'type': 'string'},
                'customer_name': {'type': 'string'},
                'product_name': {'type': 'string'},
                'quantity': {'type': 'number'},
                'price_unit': {'type': 'number'},
                'confirm_order': {'type': 'boolean'},
                'complete_order': {'type': 'boolean'},
            },
            'required': ['intent', 'response'],
        }

    def _extract_gemini_output_text(self, payload):
        texts = []
        for candidate in payload.get('candidates') or []:
            content = candidate.get('content') or {}
            for part in content.get('parts') or []:
                if part.get('text'):
                    texts.append(part['text'])
        return '\n'.join(texts).strip()

    def _extract_json_text(self, text):
        text = (text or '').strip()
        fenced = re.search(r'```(?:json)?\s*(.*?)```', text, re.IGNORECASE | re.DOTALL)
        if fenced:
            return fenced.group(1).strip()
        start = text.find('{')
        end = text.rfind('}')
        if start >= 0 and end > start:
            return text[start:end + 1]
        return text

    def _normalize_ai_plan(self, plan, prompt):
        intent = plan.get('intent') or 'unsupported'
        normalized = {
            'intent': intent,
            'planner': 'gemini',
            'scenario_type': 'manufacturing' if intent == 'run_manufacturing_test' else 'sales' if intent == 'create_sale_order' else 'generic' if intent == 'execute_odoo_commands' else 'unknown',
            'response': plan.get('response') or '',
            'model': plan.get('model') or '',
            'record_query': plan.get('record_query') or plan.get('record_name') or '',
            'commands': plan.get('commands') or [],
            'order_name': plan.get('order_name') or self._extract_order_name(prompt),
            'customer_name': plan.get('customer_name') or self._extract_customer_name(prompt),
            'product_name': plan.get('product_name') or self._extract_product_name(prompt),
            'quantity': self._safe_float(plan.get('quantity'), self._extract_quantity(prompt)),
            'price_unit': self._safe_float(plan.get('price_unit'), self._extract_price_unit(prompt)),
            'confirm_order': bool(plan.get('confirm_order')),
            'complete_order': bool(plan.get('complete_order')),
            'with_workorder': True,
        }
        if normalized['intent'] == 'open_model' and normalized['record_query']:
            normalized['intent'] = 'open_record'
        if normalized['intent'] == 'open_model':
            extracted_query = self._extract_record_query(prompt, normalized['model'])
            if extracted_query:
                normalized['intent'] = 'open_record'
                normalized['record_query'] = extracted_query
        if normalized['intent'] == 'open_record' and not normalized['record_query']:
            normalized['record_query'] = self._extract_record_query(prompt, normalized['model'])
        if normalized['intent'] in ('open_model', 'open_record') and normalized['model'] not in OPEN_MODEL_ACTIONS:
            return {
                'intent': 'unsupported',
                'planner': 'gemini',
                'scenario_type': 'unknown',
                'response': _('I can only open approved Odoo areas right now. The requested model is not allowlisted.'),
        }
        return normalized

    def _build_local_navigation_plan(self, prompt):
        text = ' '.join((prompt or '').lower().split())
        if not any(word in text for word in ('open', 'show', 'view', 'go to')):
            return False

        if 'sale' in text and 'order' in text:
            record_query = self._extract_record_query(prompt, 'sale.order')
            if record_query:
                return {
                    'intent': 'open_record',
                    'planner': 'local',
                    'scenario_type': 'unknown',
                    'response': _('Opening sale order %s.') % record_query,
                    'model': 'sale.order',
                    'record_query': record_query,
                }
            return {
                'intent': 'open_model',
                'planner': 'local',
                'scenario_type': 'unknown',
                'response': _('Opening Sales Orders.'),
                'model': 'sale.order',
            }

        sale_order_number = self._extract_record_query(prompt, 'sale.order')
        if sale_order_number:
            return {
                'intent': 'open_record',
                'planner': 'local',
                'scenario_type': 'unknown',
                'response': _('Opening sale order %s.') % sale_order_number,
                'model': 'sale.order',
                'record_query': sale_order_number,
            }

        return False

    def _build_local_sales_plan(self, prompt):
        text = ' '.join((prompt or '').lower().split())
        if 'sale' not in text or 'order' not in text:
            return False
        if not any(word in text for word in ('create', 'make', 'new', 'generate', 'test')):
            return False
        return {
            'intent': 'create_sale_order',
            'planner': 'local',
            'scenario_type': 'sales',
            'response': _('Creating a draft sale order.'),
            'order_name': self._extract_order_name(prompt),
            'customer_name': self._extract_customer_name(prompt),
            'product_name': self._extract_sale_product_name(prompt),
            'quantity': self._extract_quantity(prompt),
            'price_unit': self._extract_price_unit(prompt),
            'confirm_order': any(word in text for word in ('confirm', 'confirmed', 'validate')),
        }

    def _extract_order_name(self, prompt):
        text = prompt or ''
        for pattern in (
            r'\b(?:sale\s+order\s+)?(?:name|named|number|reference|ref)\s*(?:is|=|:)?\s*([a-zA-Z0-9][a-zA-Z0-9_./-]{0,80})',
            r'\bSO\s*([0-9]+)\b',
        ):
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                if pattern.startswith(r'\bSO'):
                    return 'SO%s' % match.group(1)
                return match.group(1).strip(' "\'.,;:')
        return ''

    def _extract_customer_name(self, prompt):
        text = prompt or ''
        for pattern in (
            r'\b(?:customer|client|partner)\s+(?:named|called|name)?\s*([a-zA-Z0-9][a-zA-Z0-9 _.-]{1,80})',
            r'\bfor\s+(?:customer|client|partner)\s+([a-zA-Z0-9][a-zA-Z0-9 _.-]{1,80})',
        ):
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                name = re.split(
                    r'\s+(?:with|and|then|product|item|qty|quantity|price|confirm)\b|[,.;]',
                    match.group(1),
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0].strip(' "\'.,;:')
                if name:
                    return name[:80]
        order_name = self._extract_order_name(prompt)
        return _('AI Test Customer %s') % order_name if order_name else _('AI Test Customer')

    def _extract_sale_product_name(self, prompt):
        text = prompt or ''
        for pattern in (
            r'\b(?:product|item)\s+(?:named|called|name)?\s*([a-zA-Z0-9][a-zA-Z0-9 _.-]{1,80})',
        ):
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                name = re.split(
                    r'\s+(?:for|customer|client|partner|qty|quantity|price|confirm)\b|[,.;]',
                    match.group(1),
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0].strip(' "\'.,;:')
                if name:
                    return name[:80]
        order_name = self._extract_order_name(prompt)
        return _('AI Test Sale Product %s') % order_name if order_name else _('AI Test Sale Product')

    def _extract_price_unit(self, prompt):
        for pattern in (
            r'(?:price|unit price)\s*(?:of|=|:)?\s*(\d+(?:\.\d+)?)',
            r'\$(\d+(?:\.\d+)?)',
        ):
            match = re.search(pattern, prompt or '', re.IGNORECASE)
            if match:
                return max(float(match.group(1)), 0.01)
        return 100.0

    def _extract_record_query(self, prompt, model_name):
        text = prompt or ''
        quoted = re.search(r'["\']([^"\']{2,120})["\']', text)
        if quoted:
            return quoted.group(1).strip()
        if model_name == 'sale.order':
            match = re.search(r'\bS0*\d+\b', text, re.IGNORECASE)
            if match:
                return match.group(0).upper()
        for pattern in (
            r'\b(?:name|named|number|reference|ref)\s+([a-zA-Z0-9][a-zA-Z0-9_./ -]{1,80})',
            r'\bopen\s+(?:the\s+)?(?:record|order|document)?\s*([a-zA-Z0-9][a-zA-Z0-9_./-]{1,80})',
        ):
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return match.group(1).strip(' "\'.,;:')
        return ''

    def _safe_float(self, value, default):
        try:
            if value in (None, ''):
                return default
            return max(float(value), 0.01)
        except (TypeError, ValueError):
            return default

    def _build_open_model_action(self, model_name):
        if model_name not in OPEN_MODEL_ACTIONS:
            raise UserError(_('That Odoo area is not allowlisted for the assistant yet.'))
        if model_name not in self.env.registry.models:
            raise UserError(_('The model %s is not installed in this database.') % model_name)
        action_info = OPEN_MODEL_ACTIONS[model_name]
        view_modes = [mode.strip() for mode in action_info['view_mode'].split(',') if mode.strip()]
        return {
            'type': 'ir.actions.act_window',
            'name': action_info['name'],
            'res_model': model_name,
            'view_mode': action_info['view_mode'],
            'views': [[False, mode] for mode in view_modes],
            'target': 'current',
        }

    def _build_open_record_action(self, model_name, record_query):
        if not record_query:
            raise UserError(_('Please provide the record name or number to open.'))
        action_info = OPEN_MODEL_ACTIONS.get(model_name)
        if not action_info:
            raise UserError(_('That Odoo area is not allowlisted for the assistant yet.'))
        if model_name not in self.env.registry.models:
            raise UserError(_('The model %s is not installed in this database.') % model_name)

        record, domain, exact = self._find_allowed_record(model_name, record_query)
        if not record:
            raise UserError(_('I could not find %(model)s matching "%(query)s".') % {
                'model': action_info['name'],
                'query': record_query,
            })
        if len(record) > 1:
            action = self._build_open_model_action(model_name)
            action.update({
                'name': _('Matching %s') % action_info['name'],
                'domain': domain,
            })
            message = _('I found multiple %(model)s matching "%(query)s", so I opened the filtered list.') % {
                'model': action_info['name'],
                'query': record_query,
            }
            self._log_command('open_record', message, payload={
                'model': model_name,
                'record_query': record_query,
                'domain': domain,
            }, result={'match_count': len(record)})
            return action, message

        record = record[0]
        message = _('Opening %(model)s %(record)s.') % {
            'model': action_info['name'][:-1] if action_info['name'].endswith('s') else action_info['name'],
            'record': record.display_name,
        }
        action = {
            'type': 'ir.actions.act_window',
            'name': record.display_name,
            'res_model': model_name,
            'res_id': record.id,
            'view_mode': 'form',
            'views': [[False, 'form']],
            'target': 'current',
        }
        self._log_command('open_record', message, payload={
            'model': model_name,
            'record_query': record_query,
            'exact': exact,
        }, result={
            'res_id': record.id,
            'display_name': record.display_name,
        })
        return action, message

    def _build_record_form_action(self, record):
        return {
            'type': 'ir.actions.act_window',
            'name': record.display_name,
            'res_model': record._name,
            'res_id': record.id,
            'view_mode': 'form',
            'views': [[False, 'form']],
            'target': 'current',
        }

    def _find_allowed_record(self, model_name, record_query):
        model = self.env[model_name].with_context(active_test=False)
        fields_to_search = [
            field for field in OPEN_MODEL_ACTIONS[model_name].get('search_fields', ())
            if field in model._fields
        ]
        if not fields_to_search:
            return model.browse(), [], False

        exact_domain = self._or_domain([(field, '=', record_query) for field in fields_to_search])
        exact_matches = model.search(exact_domain, limit=2)
        if exact_matches:
            return exact_matches, exact_domain, True

        fuzzy_domain = self._or_domain([(field, 'ilike', record_query) for field in fields_to_search])
        fuzzy_matches = model.search(fuzzy_domain, limit=2)
        return fuzzy_matches, fuzzy_domain, False

    def _or_domain(self, conditions):
        if not conditions:
            return []
        domain = [conditions[0]]
        for condition in conditions[1:]:
            domain = ['|'] + domain + [condition]
        return domain

    def _run_odoo_commands_plan(self, plan, steps):
        commands = plan.get('commands') or []
        if not isinstance(commands, list) or not commands:
            raise UserError(_('Gemini did not provide any Odoo commands to execute.'))

        refs = {}
        last_action = False
        for index, command in enumerate(commands, start=1):
            if not isinstance(command, dict):
                raise UserError(_('Command %s is not a valid object.') % index)
            result = self._execute_odoo_command(command, refs, steps, index)
            if result.get('client_action'):
                last_action = result['client_action']

        summary = plan.get('response') or _('Executed %s Odoo commands.') % len(commands)
        return {
            'summary': summary,
            'client_action': last_action,
        }

    def _execute_odoo_command(self, command, refs, steps, index):
        action = (command.get('action') or '').strip()
        if action not in {
            'search', 'create', 'find_or_create', 'write', 'call_method',
            'assert_exists', 'assert_field', 'open',
        }:
            raise UserError(_('Command %(index)s uses unsupported action "%(action)s".') % {
                'index': index,
                'action': action,
            })

        self._log_command('odoo_command', _('Executing command %s: %s') % (index, action), payload=command)

        if action == 'open':
            record = self._records_from_command_target(command, refs)
            if not record:
                raise UserError(_('Command %s could not open anything because no record was found.') % index)
            record = record[0]
            client_action = self._build_record_form_action(record)
            steps.append({
                'status': 'passed',
                'message': _('Opened %(model)s %(record)s') % {
                    'model': record._name,
                    'record': record.display_name,
                },
            })
            self._log_command('odoo_command_result', _('Opened record'), result={
                'command': index,
                'model': record._name,
                'res_id': record.id,
                'display_name': record.display_name,
            })
            return {'client_action': client_action}

        model_name = command.get('model') or self._model_from_command_target(command, refs)
        model = self._get_command_model(model_name)
        ref = command.get('ref') or ''

        if action == 'search':
            records = model.search(self._resolve_domain(command.get('domain') or [], refs), limit=int(command.get('limit') or 1))
            if ref:
                refs[ref] = records
            steps.append({
                'status': 'passed',
                'message': _('Search %(model)s found %(count)s record(s).') % {
                    'model': model_name,
                    'count': len(records),
                },
            })
            self._log_command('odoo_command_result', _('Search completed'), result={
                'command': index,
                'model': model_name,
                'ids': records.ids,
                'count': len(records),
            })
            return {}

        if action == 'find_or_create':
            domain = self._resolve_domain(command.get('domain') or [], refs)
            records = model.search(domain, limit=1)
            created = False
            if not records:
                values = self._prepare_command_values(model, command.get('values') or {}, refs)
                records = model.with_company(self.company_id).create(values)
                created = True
                self._track_record(records, 'created')
            if ref:
                refs[ref] = records
            steps.append({
                'status': 'created' if created else 'passed',
                'message': _('%(status)s %(model)s %(record)s') % {
                    'status': _('Created') if created else _('Using existing'),
                    'model': model_name,
                    'record': records.display_name,
                },
            })
            self._log_command('odoo_command_result', _('Find or create completed'), result={
                'command': index,
                'model': model_name,
                'created': created,
                'res_id': records.id,
                'display_name': records.display_name,
            })
            return {}

        if action == 'create':
            values = self._prepare_command_values(model, command.get('values') or {}, refs)
            record = model.with_company(self.company_id).create(values)
            if ref:
                refs[ref] = record
            self._track_record(record, 'created')
            steps.append({
                'status': 'created',
                'message': _('Created %(model)s %(record)s') % {
                    'model': model_name,
                    'record': record.display_name,
                },
            })
            self._log_command('odoo_command_result', _('Create completed'), result={
                'command': index,
                'model': model_name,
                'res_id': record.id,
                'display_name': record.display_name,
            })
            return {}

        records = self._records_from_command_target(command, refs, model=model)
        if action == 'write':
            if not records:
                raise UserError(_('Command %s write target did not match any records.') % index)
            values = self._prepare_command_values(records, command.get('values') or {}, refs)
            records.write(values)
            steps.append({
                'status': 'passed',
                'message': _('Updated %(count)s %(model)s record(s).') % {
                    'count': len(records),
                    'model': records._name,
                },
            })
            self._log_command('odoo_command_result', _('Write completed'), result={
                'command': index,
                'model': records._name,
                'ids': records.ids,
            })
            return {}

        if action == 'call_method':
            method = command.get('method') or ''
            self._check_safe_method(records._name, method)
            if not records:
                raise UserError(_('Command %s method target did not match any records.') % index)
            args = self._resolve_command_value(command.get('args') or [], refs)
            kwargs = self._resolve_command_value(command.get('kwargs') or {}, refs)
            method_result = getattr(records, method)(*(args or []), **(kwargs or {}))
            steps.append({
                'status': 'passed',
                'message': _('Called %(method)s on %(model)s.') % {
                    'method': method,
                    'model': records._name,
                },
            })
            self._log_command('odoo_command_result', _('Method call completed'), result={
                'command': index,
                'model': records._name,
                'ids': records.ids,
                'method': method,
                'result': method_result if isinstance(method_result, (str, int, float, bool, dict, list)) else str(method_result),
            })
            return {'client_action': method_result if isinstance(method_result, dict) else False}

        if action == 'assert_exists':
            if not records:
                raise UserError(command.get('message') or _('Expected record was not found.'))
            steps.append({
                'status': 'passed',
                'message': command.get('message') or _('Record exists.'),
            })
            return {}

        if action == 'assert_field':
            if not records:
                raise UserError(_('Command %s assertion target did not match any records.') % index)
            field_name = command.get('field')
            if field_name not in records._fields:
                raise UserError(_('Field %(field)s does not exist on %(model)s.') % {
                    'field': field_name,
                    'model': records._name,
                })
            actual = records[0][field_name]
            expected = self._resolve_command_value(command.get('expected'), refs)
            operator = command.get('operator') or '='
            if not self._compare_command_values(actual, operator, expected):
                raise UserError(command.get('message') or _('Assertion failed for %s.') % field_name)
            steps.append({
                'status': 'passed',
                'message': command.get('message') or _('Assertion passed for %s.') % field_name,
            })
            return {}

        return {}

    def _get_command_model(self, model_name):
        if not model_name:
            raise UserError(_('Command is missing a model.'))
        if model_name.startswith(BLOCKED_COMMAND_MODELS) or model_name in BLOCKED_COMMAND_MODELS:
            raise UserError(_('The model %s is blocked for AI command execution.') % model_name)
        if model_name not in self.env.registry.models:
            raise UserError(_('The model %s is not installed in this database.') % model_name)
        return self.env[model_name].with_context(active_test=False)

    def _model_from_command_target(self, command, refs):
        target = command.get('target') or command.get('ref')
        if target and target in refs:
            return refs[target]._name
        return command.get('model')

    def _records_from_command_target(self, command, refs, model=False):
        target = command.get('target') or command.get('ref')
        if target and target in refs:
            return refs[target]
        model = model or self._get_command_model(command.get('model'))
        if command.get('res_id'):
            return model.browse(int(command['res_id'])).exists()
        domain = self._resolve_domain(command.get('domain') or [], refs)
        if domain:
            return model.search(domain, limit=int(command.get('limit') or 1))
        return model.browse()

    def _prepare_command_values(self, record_or_model, values, refs):
        if not isinstance(values, dict):
            raise UserError(_('Command values must be an object.'))
        model = record_or_model
        prepared = {}
        for field_name, value in values.items():
            field_name = self._normalize_field_name(model, field_name)
            if field_name not in model._fields:
                continue
            field = model._fields[field_name]
            resolved = self._resolve_command_value(value, refs)
            if field.type in ('one2many', 'many2many') and isinstance(resolved, list):
                comodel = self.env[field.comodel_name]
                prepared[field_name] = [
                    (0, 0, self._prepare_command_values(comodel, line, refs))
                    if isinstance(line, dict) else line
                    for line in resolved
                ]
            elif field.type == 'many2one' and hasattr(resolved, 'id'):
                prepared[field_name] = resolved.id
            else:
                prepared[field_name] = resolved
        return prepared

    def _normalize_field_name(self, model, field_name):
        if model._name == 'sale.order.line' and field_name == 'product_uom' and 'product_uom_id' in model._fields:
            return 'product_uom_id'
        return field_name

    def _resolve_domain(self, domain, refs):
        return self._resolve_command_value(domain, refs)

    def _resolve_command_value(self, value, refs):
        if isinstance(value, str):
            if value.startswith('$'):
                return self._resolve_ref_token(value[1:], refs)
            return value
        if isinstance(value, list):
            return [self._resolve_command_value(item, refs) for item in value]
        if isinstance(value, dict):
            if 'ref' in value:
                record = refs.get(value['ref'])
                if not record:
                    raise UserError(_('Unknown command ref: %s') % value['ref'])
                if value.get('field'):
                    return record[0][value['field']]
                return record.id if len(record) == 1 else record.ids
            return {
                key: self._resolve_command_value(item, refs)
                for key, item in value.items()
            }
        return value

    def _resolve_ref_token(self, token, refs):
        parts = token.split('.', 1)
        ref_name = parts[0]
        record = refs.get(ref_name)
        if not record:
            raise UserError(_('Unknown command ref: %s') % ref_name)
        if len(parts) == 1:
            return record
        field_name = parts[1]
        if field_name == 'id':
            return record.id if len(record) == 1 else record.ids
        return record[0][field_name]

    def _check_safe_method(self, model_name, method):
        if method not in SAFE_MODEL_METHODS.get(model_name, set()):
            raise UserError(_('Method %(method)s on %(model)s is not allowlisted for AI command execution.') % {
                'method': method,
                'model': model_name,
            })

    def _compare_command_values(self, actual, operator, expected):
        if hasattr(actual, 'id'):
            actual = actual.id
        if operator in ('=', '=='):
            return actual == expected
        if operator == '!=':
            return actual != expected
        if operator == 'in':
            return actual in expected
        if operator == 'not in':
            return actual not in expected
        if operator == '>':
            return actual > expected
        if operator == '>=':
            return actual >= expected
        if operator == '<':
            return actual < expected
        if operator == '<=':
            return actual <= expected
        raise UserError(_('Unsupported assertion operator: %s') % operator)

    def _build_plan(self, prompt):
        text = (prompt or '').lower()
        if not self._is_manufacturing_prompt(text):
            raise UserError(_(
                'I can safely run manufacturing scenarios right now. '
                'Try: "Create a manufacturing order and verify stock moves."'
            ))

        return {
            'scenario_type': 'manufacturing',
            'product_name': self._extract_product_name(prompt),
            'quantity': self._extract_quantity(prompt),
            'complete_order': any(word in text for word in ('mark done', 'complete', 'produce it', 'finish')),
            'with_workorder': True,
        }

    def _is_manufacturing_prompt(self, text):
        text = ' '.join((text or '').split())
        manufacturing_tokens = (
            'manufactur',
            'manufac',
            'mfg',
            'production order',
            'mrp',
            'bill of material',
            'bom',
            'produce',
            'work order',
            'workorder',
            'stock move',
            'stock moves',
        )
        return any(token in text for token in manufacturing_tokens) or bool(re.search(r'\bmo\b', text))

    def _extract_product_name(self, prompt):
        quoted = re.search(r'["\']([^"\']{3,80})["\']', prompt or '')
        if quoted:
            return quoted.group(1).strip()

        for pattern in (
            r'(?:product|item)\s+(?:named|called|name)?\s*([a-zA-Z0-9][a-zA-Z0-9 _.-]{2,80})',
            r'\bfor\s+([a-zA-Z0-9][a-zA-Z0-9 _.-]{2,80})',
        ):
            product_match = re.search(pattern, prompt or '', re.IGNORECASE)
            if product_match:
                name = product_match.group(1)
                name = re.split(
                    r'\s+(?:with|and|then|qty|quantity|confirm|produce|verify|test)\b|[,.;]',
                    name,
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0]
                name = name.strip(' "\'.,;:')
                if name:
                    return name[:80]

        return _('AI Test Finished Product')

    def _extract_quantity(self, prompt):
        patterns = (
            r'(?:qty|quantity)\s*(?:of|=|:)?\s*(\d+(?:\.\d+)?)',
            r'(\d+(?:\.\d+)?)\s*(?:unit|units|pcs|pieces|qty|quantity)',
            r'produce\s+(\d+(?:\.\d+)?)',
        )
        for pattern in patterns:
            match = re.search(pattern, prompt or '', re.IGNORECASE)
            if match:
                return max(float(match.group(1)), 0.01)
        return 1.0

    def _run_sale_order_plan(self, plan, steps):
        partner, partner_created = self._find_or_create_sale_customer(plan.get('customer_name'))
        self._add_step(
            steps,
            'created' if partner_created else 'passed',
            _('Created customer %s') % partner.display_name if partner_created else _('Using customer %s') % partner.display_name,
            partner if partner_created else False,
        )

        product, product_created = self._find_or_create_sale_product(
            plan.get('product_name'),
            plan.get('price_unit') or 100.0,
        )
        self._add_step(
            steps,
            'created' if product_created else 'passed',
            _('Created product %s') % product.display_name if product_created else _('Using product %s') % product.display_name,
            product if product_created else False,
        )

        sale_order = self._create_sale_order(plan, partner, product)
        self._add_step(steps, 'created', _('Created sale order %s') % sale_order.display_name, sale_order)

        if plan.get('confirm_order'):
            sale_order.action_confirm()
            self._add_step(steps, 'passed', _('Confirmed sale order %s') % sale_order.display_name, sale_order)

        self._assert_step(
            steps,
            bool(sale_order.order_line),
            _('Sale order line was created.'),
            _('No sale order line was created.'),
        )
        self._log_command('create_sale_order', _('Created sale order'), payload=plan, result={
            'res_id': sale_order.id,
            'name': sale_order.name,
            'partner': partner.display_name,
            'product': product.display_name,
            'state': sale_order.state,
        })

        summary = _('Created sale order %(order)s for %(customer)s with %(quantity)s x %(product)s.') % {
            'order': sale_order.display_name,
            'customer': partner.display_name,
            'quantity': plan.get('quantity') or 1.0,
            'product': product.display_name,
        }
        return {
            'sale_order': sale_order,
            'summary': summary,
            'client_action': self._build_record_form_action(sale_order),
        }

    def _find_or_create_sale_customer(self, customer_name):
        customer_name = (customer_name or _('AI Test Customer')).strip()
        partner = self.env['res.partner'].search([('name', '=', customer_name)], limit=1)
        if partner:
            return partner, False
        partner = self.env['res.partner'].create({
            'name': customer_name,
            'customer_rank': 1,
        })
        return partner, True

    def _find_or_create_sale_product(self, product_name, price_unit):
        product_name = (product_name or _('AI Test Sale Product')).strip()
        product = self.env['product.product'].search([('name', '=', product_name)], limit=1)
        if product:
            return product, False
        uom = self.env.ref('uom.product_uom_unit', raise_if_not_found=False)
        values = {
            'name': product_name,
            'default_code': 'AI-SALE-%s' % self.id,
            'type': 'consu',
            'sale_ok': True,
            'purchase_ok': False,
            'list_price': price_unit or 100.0,
        }
        if 'is_storable' in self.env['product.template']._fields:
            values['is_storable'] = False
        if uom:
            values['uom_id'] = uom.id
            if 'uom_po_id' in self.env['product.template']._fields:
                values['uom_po_id'] = uom.id
        template = self.env['product.template'].with_company(self.company_id).create(values)
        return template.product_variant_id, True

    def _create_sale_order(self, plan, partner, product):
        order_name = (plan.get('order_name') or '').strip()
        quantity = plan.get('quantity') or 1.0
        price_unit = plan.get('price_unit') or product.lst_price or 100.0
        values = {
            'partner_id': partner.id,
            'company_id': self.company_id.id,
            'client_order_ref': order_name or self.name,
            'order_line': [(0, 0, self._build_sale_order_line_values(product, quantity, price_unit))],
        }
        if order_name:
            values['name'] = order_name
        return self.env['sale.order'].with_company(self.company_id).create(values)

    def _build_sale_order_line_values(self, product, quantity, price_unit):
        line_values = {
            'product_id': product.id,
            'name': product.display_name,
            'product_uom_qty': quantity,
            'price_unit': price_unit,
        }
        line_model = self.env['sale.order.line']
        if 'product_uom_id' in line_model._fields:
            line_values['product_uom_id'] = product.uom_id.id
        elif 'product_uom' in line_model._fields:
            line_values['product_uom'] = product.uom_id.id
        return line_values

    def _run_manufacturing_plan(self, plan, steps):
        product = self._create_test_product(plan['product_name'], 'FG')
        self._add_step(steps, 'created', _('Created finished product %s') % product.display_name, product)

        component = self._create_test_product('%s Component' % plan['product_name'], 'COMP')
        self._add_step(steps, 'created', _('Created component product %s') % component.display_name, component)

        workcenter = False
        if plan['with_workorder']:
            workcenter = self._create_test_workcenter()
            self._add_step(steps, 'created', _('Created work center %s') % workcenter.display_name, workcenter)

        bom = self._create_test_bom(product, component, workcenter)
        self._add_step(steps, 'created', _('Created bill of materials %s') % bom.display_name, bom)

        production = self._create_test_mo(product, bom, plan['quantity'])
        self._add_step(steps, 'created', _('Created manufacturing order %s') % production.display_name, production)

        production.action_confirm()
        self._add_step(steps, 'passed', _('Confirmed manufacturing order %s') % production.display_name, production)

        self._assert_step(
            steps,
            bool(production.move_raw_ids),
            _('Raw material stock moves were created.'),
            _('No raw material stock moves were created.'),
        )
        self._assert_step(
            steps,
            bool(production.move_finished_ids.filtered(lambda move: move.product_id == product)),
            _('Finished product stock move was created.'),
            _('No finished product stock move was created.'),
        )
        self._assert_step(
            steps,
            bool(production.workorder_ids),
            _('Work order was generated.'),
            _('No work order was generated.'),
        )

        if plan['complete_order']:
            self._complete_production(production)
            self._add_step(steps, 'passed', _('Marked manufacturing order as done.'), production)

        production.invalidate_recordset()
        return {
            'production': production,
            'product': product,
            'quantity': plan['quantity'],
            'raw_move_count': len(production.move_raw_ids),
            'finished_move_count': len(production.move_finished_ids),
            'workorder_count': len(production.workorder_ids),
            'state': production.state,
        }

    def _create_test_product(self, name, code_suffix):
        uom = self.env.ref('uom.product_uom_unit', raise_if_not_found=False)
        values = {
            'name': '%s %s' % (name, self.id),
            'default_code': 'AI-TEST-%s-%s' % (self.id, code_suffix),
            'type': 'consu',
            'is_storable': True,
            'sale_ok': False,
            'purchase_ok': False,
        }
        if uom:
            values.update({
                'uom_id': uom.id,
            })
        template = self.env['product.template'].with_company(self.company_id).create(values)
        return template.product_variant_id

    def _create_test_workcenter(self):
        return self.env['mrp.workcenter'].with_company(self.company_id).create({
            'name': 'AI Test Work Center %s' % self.id,
            'code': 'AI-TEST-%s' % self.id,
            'time_start': 0.0,
            'time_stop': 0.0,
        })

    def _create_test_bom(self, product, component, workcenter=False):
        operation_commands = []
        if workcenter:
            operation_commands.append((0, 0, {
                'name': _('AI Test Assembly'),
                'workcenter_id': workcenter.id,
                'time_cycle_manual': 5.0,
            }))

        return self.env['mrp.bom'].with_company(self.company_id).create({
            'product_tmpl_id': product.product_tmpl_id.id,
            'product_id': product.id,
            'product_qty': 1.0,
            'product_uom_id': product.uom_id.id,
            'type': 'normal',
            'company_id': self.company_id.id,
            'bom_line_ids': [(0, 0, {
                'product_id': component.id,
                'product_qty': 1.0,
                'product_uom_id': component.uom_id.id,
            })],
            'operation_ids': operation_commands,
        })

    def _create_test_mo(self, product, bom, quantity):
        return self.env['mrp.production'].with_company(self.company_id).create({
            'product_id': product.id,
            'product_qty': quantity,
            'product_uom_id': product.uom_id.id,
            'bom_id': bom.id,
            'origin': self.name,
            'company_id': self.company_id.id,
        })

    def _complete_production(self, production):
        production.qty_producing = production.product_qty
        production.set_qty_producing()
        for move in production.move_raw_ids.filtered(lambda item: item.state not in ('done', 'cancel')):
            move.quantity = move.product_uom_qty
        result = production.button_mark_done()
        if isinstance(result, dict):
            raise UserError(_(
                'Odoo opened an extra completion wizard instead of finishing directly. '
                'The manufacturing order was prepared but not marked done.'
            ))

    def _add_step(self, steps, status, message, record=False):
        step = {
            'status': status,
            'message': message,
        }
        if record:
            step.update({
                'model': record._name,
                'res_id': record.id,
                'display_name': record.display_name,
            })
            if status == 'created':
                self._track_record(record, status)
        steps.append(step)

    def _assert_step(self, steps, condition, success_message, failure_message):
        if not condition:
            steps.append({
                'status': 'failed',
                'message': failure_message,
            })
            raise UserError(failure_message)
        steps.append({
            'status': 'passed',
            'message': success_message,
        })

    def _track_record(self, record, action):
        self.env['ai.test.assistant.record.ref'].create({
            'run_id': self.id,
            'res_model': record._name,
            'res_id': record.id,
            'record_name': record.display_name,
            'action': action,
        })

    def _cleanup_tracked_records(self):
        for ref in self.record_ref_ids.sorted('id', reverse=True):
            if ref.status == 'deleted':
                continue
            try:
                record = self.env[ref.res_model].browse(ref.res_id).exists()
                if record:
                    if ref.res_model == 'mrp.production' and record.state not in ('cancel', 'done'):
                        record.action_cancel()
                    record.unlink()
                ref.write({
                    'status': 'deleted',
                    'notes': False,
                })
            except Exception as error:
                try:
                    record = self.env[ref.res_model].browse(ref.res_id).exists()
                    if record and 'active' in record._fields:
                        record.active = False
                        ref.write({
                            'status': 'deleted',
                            'notes': _('Record could not be removed, so it was archived instead.'),
                        })
                        continue
                except Exception:
                    pass
                ref.write({
                    'status': 'cleanup_failed',
                    'notes': str(error),
                })

    def _build_summary(self, result, steps, plan=False):
        fallback = _(
            'Manufacturing test completed: MO %(mo)s is %(state)s. '
            '%(raw)d raw moves, %(finished)d finished moves, and %(workorders)d work orders were verified.'
        ) % {
            'mo': result['production'].display_name,
            'state': result['state'],
            'raw': result['raw_move_count'],
            'finished': result['finished_move_count'],
            'workorders': result['workorder_count'],
        }
        if not self._is_ai_enabled() or (plan or {}).get('planner') != 'gemini':
            return fallback
        return self._build_gemini_conclusion(result, steps, fallback)

    def _build_gemini_conclusion(self, result, steps, fallback):
        context = json.dumps({
            'manufacturing_order': result['production'].display_name,
            'state': result['state'],
            'quantity': result['quantity'],
            'raw_move_count': result['raw_move_count'],
            'finished_move_count': result['finished_move_count'],
            'workorder_count': result['workorder_count'],
            'steps': steps,
        }, indent=2)
        system_prompt = _(
            'You are concluding an Odoo QA test from verified server-side facts.\n'
            'Do not invent records or checks. State whether the scenario passed and briefly why.\n'
            'Keep the answer under 60 words.'
        )
        try:
            response = self._request_gemini_text(
                prompt=context,
                system_prompt=system_prompt,
                purpose='summary',
            )
        except Exception:
            _logger.exception('Gemini could not summarize the assistant run')
            return fallback
        return response or fallback

    def _log_command(self, command_type, summary, payload=False, result=False, status='ok'):
        self.ensure_one()
        self.env['ai.test.assistant.command.log'].create({
            'run_id': self.id,
            'sequence': len(self.command_log_ids) + 1,
            'command_type': command_type,
            'status': status,
            'summary': summary,
            'payload': json.dumps(payload or {}, indent=2, default=str),
            'result': json.dumps(result or {}, indent=2, default=str),
        })

    def _response_payload(self, ok, summary=False, error=False, client_action=False):
        self.ensure_one()
        return {
            'ok': ok,
            'run_id': self.id,
            'name': self.name,
            'state': self.state,
            'summary': summary or self.result_summary or '',
            'error': error or self.error or '',
            'client_action': client_action or False,
            'records': [{
                'model': ref.res_model,
                'res_id': ref.res_id,
                'display_name': ref.record_name,
                'status': ref.status,
            } for ref in self.record_ref_ids],
        }


class AiTestAssistantRecordRef(models.Model):
    _name = 'ai.test.assistant.record.ref'
    _description = 'AI Test Assistant Tracked Record'
    _order = 'id desc'

    run_id = fields.Many2one(
        'ai.test.assistant.run',
        required=True,
        ondelete='cascade',
    )
    res_model = fields.Char(required=True, readonly=True)
    res_id = fields.Integer(required=True, readonly=True)
    record_name = fields.Char(string='Record', readonly=True)
    action = fields.Selection([
        ('created', 'Created'),
        ('verified', 'Verified'),
    ], default='created', readonly=True)
    status = fields.Selection([
        ('active', 'Active'),
        ('deleted', 'Deleted'),
        ('cleanup_failed', 'Cleanup Failed'),
    ], default='active', readonly=True)
    notes = fields.Text(readonly=True)

    def action_open_record(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.record_name,
            'res_model': self.res_model,
            'res_id': self.res_id,
            'view_mode': 'form',
            'views': [[False, 'form']],
            'target': 'current',
        }


class AiTestAssistantCommandLog(models.Model):
    _name = 'ai.test.assistant.command.log'
    _description = 'AI Test Assistant Command Log'
    _order = 'run_id desc, sequence asc, id asc'

    run_id = fields.Many2one(
        'ai.test.assistant.run',
        required=True,
        ondelete='cascade',
    )
    sequence = fields.Integer(default=10, readonly=True)
    command_type = fields.Char(required=True, readonly=True)
    status = fields.Selection([
        ('ok', 'OK'),
        ('failed', 'Failed'),
        ('info', 'Info'),
    ], default='ok', readonly=True)
    summary = fields.Char(readonly=True)
    payload = fields.Text(readonly=True)
    result = fields.Text(readonly=True)
