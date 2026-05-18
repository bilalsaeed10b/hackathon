import contextlib
import logging
from contextvars import ContextVar

from odoo import api, fields, models


_blink_log_env = ContextVar('blink_order_log_env', default=None)
_blink_log_id = ContextVar('blink_order_log_id', default=False)
_blink_log_buffer = ContextVar('blink_order_log_buffer', default=None)


class BlinkOrderLogLine(models.Model):
    _name = 'blink.order.log.line'
    _description = 'Blink Order Processing Log Line'
    _order = 'date asc, id asc'

    order_log_id = fields.Many2one('blink.order.log', string="Order Log", required=True, ondelete='cascade')
    date = fields.Datetime(string="Date", default=fields.Datetime.now, required=True)
    level = fields.Selection(
        [
            ('debug', 'Debug'),
            ('info', 'Info'),
            ('warning', 'Warning'),
            ('error', 'Error'),
            ('critical', 'Critical'),
        ],
        string="Level",
        required=True,
        default='info',
    )
    source = fields.Char(string="Source")
    message = fields.Text(string="Message", required=True)


class BlinkOrderPersistentLogHandler(logging.Handler):
    """Copies Blink logger records into the active blink.order.log record."""

    def emit(self, record):
        env = _blink_log_env.get()
        if not env:
            return

        values = {
            'date': fields.Datetime.now(),
            'level': self._level_from_record(record),
            'source': '%s:%s' % (record.name, record.lineno),
            'message': self.format(record),
        }
        order_log_id = _blink_log_id.get()
        if not order_log_id:
            buffer = _blink_log_buffer.get()
            if buffer is not None:
                buffer.append(values)
            return

        self._create_line(env, order_log_id, values)

    def _level_from_record(self, record):
        if record.levelno >= logging.CRITICAL:
            return 'critical'
        if record.levelno >= logging.ERROR:
            return 'error'
        if record.levelno >= logging.WARNING:
            return 'warning'
        if record.levelno <= logging.DEBUG:
            return 'debug'
        return 'info'

    def _create_line(self, env, order_log_id, values):
        try:
            values = dict(values, order_log_id=order_log_id)
            env['blink.order.log.line'].sudo().create(values)
        except Exception:
            # Logging must never break order processing.
            return


def install_blink_order_log_handler():
    formatter = logging.Formatter('%(message)s')
    for logger_name in (
        'odoo.addons.blink_integration.controllers.blinkco_integration',
        'odoo.addons.blink_integration.controllers.blink_status_webhook',
        'odoo.addons.blink_integration.models.blink_tracker',
        'odoo.addons.blink_integration.wizards.blink_refetch_wizard',
    ):
        logger = logging.getLogger(logger_name)
        if not any(isinstance(handler, BlinkOrderPersistentLogHandler) for handler in logger.handlers):
            handler = BlinkOrderPersistentLogHandler()
            handler.setLevel(logging.DEBUG)
            handler.setFormatter(formatter)
            logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)


def bind_blink_order_log(order_log):
    if not order_log:
        return

    order_log = order_log.sudo()
    _blink_log_id.set(order_log.id)
    env = _blink_log_env.get() or order_log.env
    buffer = _blink_log_buffer.get() or []
    if not buffer:
        return

    line_model = env['blink.order.log.line'].sudo()
    for values in buffer:
        try:
            line_model.create(dict(values, order_log_id=order_log.id))
        except Exception:
            continue
    buffer.clear()


@contextlib.contextmanager
def blink_order_log_capture(env, order_log=False):
    token_env = _blink_log_env.set(env)
    token_id = _blink_log_id.set(order_log.id if order_log else False)
    token_buffer = _blink_log_buffer.set([])
    try:
        if order_log:
            bind_blink_order_log(order_log)
        yield
    finally:
        _blink_log_buffer.reset(token_buffer)
        _blink_log_id.reset(token_id)
        _blink_log_env.reset(token_env)


install_blink_order_log_handler()
