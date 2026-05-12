from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ai_test_assistant_ai_enabled = fields.Boolean(
        string='Use Gemini Planner',
        config_parameter='ai_test_assistant.ai_enabled',
        default=True,
    )
    ai_test_assistant_google_api_key = fields.Char(
        string='Google AI API Key',
        config_parameter='ai_test_assistant.google_api_key',
    )
    ai_test_assistant_gemini_model = fields.Selection(
        selection=[
            ('gemini-2.5-flash', 'Gemini 2.5 Flash'),
            ('gemini-2.5-pro', 'Gemini 2.5 Pro'),
            ('gemini-1.5-flash', 'Gemini 1.5 Flash'),
            ('gemini-1.5-pro', 'Gemini 1.5 Pro'),
        ],
        string='Gemini Model',
        config_parameter='ai_test_assistant.gemini_model',
        default='gemini-2.5-flash',
    )
