from odoo import _
from odoo import http
from odoo.http import request


class AiTestAssistantController(http.Controller):

    @http.route('/ai_test_assistant/run', type='jsonrpc', auth='user', methods=['POST'])
    def run(self, prompt=None, **kwargs):
        prompt = prompt or kwargs.get('message')
        ui_context = kwargs.get('ui_context') or {}
        if not prompt or not prompt.strip():
            return {
                'ok': False,
                'error': _('Please provide a test scenario.'),
            }
        return request.env['ai.test.assistant.run'].run_from_prompt(prompt.strip(), ui_context=ui_context)
