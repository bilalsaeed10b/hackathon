import json
import logging
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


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
    ], default='local', readonly=True, required=True)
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
            'result_summary': False,
            'step_log': False,
            'error': False,
        })
        try:
            plan = self._build_plan(self.prompt)
            self.scenario_type = plan['scenario_type']

            if plan['scenario_type'] == 'manufacturing':
                result = self._run_manufacturing_plan(plan, steps)
            else:
                raise UserError(_('This assistant can only run manufacturing scenarios in this version.'))

            summary = self._build_summary(result, steps)
            self.write({
                'state': 'done',
                'result_summary': summary,
                'step_log': json.dumps(steps, indent=2),
            })
            return self._response_payload(ok=True, summary=summary)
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

    def _build_summary(self, result, steps):
        return _(
            'Manufacturing test completed: MO %(mo)s is %(state)s. '
            '%(raw)d raw moves, %(finished)d finished moves, and %(workorders)d work orders were verified.'
        ) % {
            'mo': result['production'].display_name,
            'state': result['state'],
            'raw': result['raw_move_count'],
            'finished': result['finished_move_count'],
            'workorders': result['workorder_count'],
        }

    def _response_payload(self, ok, summary=False, error=False):
        self.ensure_one()
        return {
            'ok': ok,
            'run_id': self.id,
            'name': self.name,
            'state': self.state,
            'summary': summary or self.result_summary or '',
            'error': error or self.error or '',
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
