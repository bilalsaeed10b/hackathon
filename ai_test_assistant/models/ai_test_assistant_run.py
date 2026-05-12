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

OPEN_MODEL_ACTIONS = {
    'sale.order': {'name': 'Sales Orders', 'view_mode': 'list,form'},
    'purchase.order': {'name': 'Purchase Orders', 'view_mode': 'list,form'},
    'mrp.production': {'name': 'Manufacturing Orders', 'view_mode': 'list,form'},
    'stock.picking': {'name': 'Transfers', 'view_mode': 'list,form'},
    'product.product': {'name': 'Products', 'view_mode': 'list,form'},
    'product.template': {'name': 'Products', 'view_mode': 'list,form'},
    'res.partner': {'name': 'Contacts', 'view_mode': 'list,form'},
    'account.move': {'name': 'Invoices / Bills', 'view_mode': 'list,form'},
    'account.payment': {'name': 'Payments', 'view_mode': 'list,form'},
    'crm.lead': {'name': 'CRM Pipeline', 'view_mode': 'kanban,list,form'},
}


class AiTestAssistantRun(models.Model):
    _name = 'ai.test.assistant.run'
    _description = 'AI Test Assistant Run'
    _order = 'create_date desc, id desc'

    name = fields.Char(default=lambda self: self._default_name(), copy=False, required=True)
    prompt = fields.Text(required=True)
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
    record_count = fields.Integer(compute='_compute_record_count')

    @api.model
    def _default_name(self):
        return _('AI Test %s') % fields.Datetime.now()

    @api.depends('record_ref_ids')
    def _compute_record_count(self):
        for run in self:
            run.record_count = len(run.record_ref_ids)

    @api.model
    def run_from_prompt(self, prompt):
        run = self.create({
            'prompt': prompt,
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
        self.write({
            'state': 'running',
            'scenario_type': 'unknown',
            'ai_plan': False,
            'result_summary': False,
            'step_log': False,
            'error': False,
        })
        try:
            plan = self._build_assistant_plan(self.prompt)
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
            self.write({
                'state': 'failed',
                'error': message,
                'result_summary': message,
                'step_log': json.dumps(steps, indent=2),
            })
            return self._response_payload(ok=False, error=message)

    def _build_assistant_plan(self, prompt):
        if self._is_ai_enabled():
            return self._build_gemini_plan(prompt)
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

        if intent == 'open_model':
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
            '- run_manufacturing_test: create a safe test manufacturing order, confirm it, and verify stock moves and work orders.\n'
            '- unsupported: explain why no safe action exists yet.\n'
            'For "open sale order", choose open_model with model sale.order.\n'
            'For manufacturing/MO/production-order test creation, choose run_manufacturing_test.\n'
            'If the user asks to delete, post payments, send emails, run Python, run SQL, or perform irreversible actions, choose unsupported.\n'
            'Return JSON only with these keys: intent, response, model, product_name, quantity, complete_order.'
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
        except ValueError as error:
            raise UserError(_('Gemini returned a plan that was not valid JSON: %s') % output_text[:500]) from error

        return self._normalize_ai_plan(plan, prompt)

    def _request_gemini_text(self, prompt, system_prompt='', schema=False, temperature=0.2):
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
            raise UserError(_('Could not connect to Gemini: %s') % error) from error

        if response.status_code >= 400:
            raise UserError(_('Gemini request failed (HTTP %s): %s') % (response.status_code, response.text[:500]))

        try:
            payload = response.json()
        except ValueError as error:
            raise UserError(_('Gemini returned a non-JSON response.')) from error

        return self._extract_gemini_output_text(payload)

    def _gemini_plan_schema(self):
        return {
            'type': 'object',
            'properties': {
                'intent': {
                    'type': 'string',
                    'enum': ['chat', 'open_model', 'run_manufacturing_test', 'unsupported'],
                },
                'response': {'type': 'string'},
                'model': {'type': 'string'},
                'product_name': {'type': 'string'},
                'quantity': {'type': 'number'},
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
            'scenario_type': 'manufacturing' if intent == 'run_manufacturing_test' else 'unknown',
            'response': plan.get('response') or '',
            'model': plan.get('model') or '',
            'product_name': plan.get('product_name') or self._extract_product_name(prompt),
            'quantity': self._safe_float(plan.get('quantity'), self._extract_quantity(prompt)),
            'complete_order': bool(plan.get('complete_order')),
            'with_workorder': True,
        }
        if normalized['intent'] == 'open_model' and normalized['model'] not in OPEN_MODEL_ACTIONS:
            return {
                'intent': 'unsupported',
                'planner': 'gemini',
                'scenario_type': 'unknown',
                'response': _('I can only open approved Odoo areas right now. The requested model is not allowlisted.'),
            }
        return normalized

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
        return {
            'type': 'ir.actions.act_window',
            'name': action_info['name'],
            'res_model': model_name,
            'view_mode': action_info['view_mode'],
            'target': 'current',
        }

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
            )
        except Exception:
            _logger.exception('Gemini could not summarize the assistant run')
            return fallback
        return response or fallback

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
            'target': 'current',
        }
