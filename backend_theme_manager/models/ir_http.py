from odoo import models


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        session_info = super().session_info()
        if session_info.get('is_internal_user'):
            session_info['backend_theme_manager'] = self.env.user._get_backend_theme_client_payload()
        return session_info

