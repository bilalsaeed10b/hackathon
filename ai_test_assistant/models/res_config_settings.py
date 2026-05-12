from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ai_test_assistant_ai_enabled = fields.Boolean(
        string='Use AI Planner',
        config_parameter='ai_test_assistant.ai_enabled',
        default=True,
    )
    ai_test_assistant_openai_api_key = fields.Char(
        string='OpenAI API Key',
        config_parameter='ai_test_assistant.openai_api_key',
    )
    ai_test_assistant_openai_model = fields.Char(
        string='OpenAI Model',
        config_parameter='ai_test_assistant.openai_model',
        default='gpt-4o-mini',
    )
    ai_test_assistant_openai_base_url = fields.Char(
        string='OpenAI Base URL',
        config_parameter='ai_test_assistant.openai_base_url',
        default='https://api.openai.com/v1',
    )
