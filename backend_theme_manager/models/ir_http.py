from odoo import models


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    def _get_backend_theme_color_scheme(self):
        user = self.env.user
        if not user or not user._is_internal():
            return False
        theme = user._get_effective_backend_theme()
        return user._get_backend_theme_color_scheme(theme)

    def color_scheme(self):
        return self._get_backend_theme_color_scheme() or super().color_scheme()

    def session_info(self):
        session_info = super().session_info()
        if session_info.get('is_internal_user'):
            payload = self.env.user._get_backend_theme_client_payload()
            session_info['backend_theme_manager'] = payload
            if payload.get('colorScheme') and session_info.get('user_settings'):
                session_info['user_settings']['color_scheme'] = payload['colorScheme']
        return session_info
