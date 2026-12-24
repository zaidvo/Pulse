"""Read-only till diagnostics. Never send raw sync messages or payloads to POS."""
from datetime import timedelta
import logging
import os

from odoo import api, fields, models
from odoo.exceptions import AccessError

_logger = logging.getLogger(__name__)
KINDS = {'session_open': 'Opening', 'session_close': 'Closing', 'cash': 'Cash movement', 'sale': 'Sale'}


def reason(message):
    text = (message or '').lower()
    for match, explanation in (
        ('transport', 'Central did not return a usable response. Check the connection.'),
        ('http 401', 'Central rejected the login. Ask a manager to check the API key.'),
        ('http 403', 'Central denied access. Ask a manager to check permissions.'),
        ('http ', 'Central is unavailable or rejected the request.'),
        ('unsupported sale', 'This sale needs manager review.'),
        ('manual reconciliation', 'Card or accounting adjustments need manager review.'),
        ('upgrade', 'Central needs an addon upgrade.'),
        ('locked', 'The accounting period is locked.'),
        ('barcode', 'Check the product barcode and internal reference.'),
        ('sku', 'Check the product reference.'),
        ('product', 'Check the product and its variants on both registers.'),
        ('tax', 'Check the original tax and totals on both registers.'),
        ('payment', 'Check payment methods and amounts on both registers.'),
        ('drawer', 'Check opening cash and cash movements on both registers.'),
        ('stock', 'Check the inventory transfer on central.'),
        ('register', 'Check the corresponding register session on central.'),
    ):
        if match in text:
            return explanation
    return 'Ask a manager to check the sync records.'


class SyncActivity(models.Model):
    _name = 'pos.sync.activity'
    _description = 'Local sync connection history'
    _order = 'id desc'

    config_id = fields.Many2one('pos.config', required=True, index=True, ondelete='cascade')
    channel = fields.Char(required=True)
    detail = fields.Char(required=True)
    successful = fields.Boolean()

    @api.model
    def _record(self, channel, detail, successful=False):
        # One row per change of status, even if a worker retries every minute.
        config = int(os.environ['POS_SYNC_CONFIG'])
        history = self.sudo()
        domain = [('config_id', '=', config), ('channel', '=', channel)]
        last = history.search(domain, limit=1)
        if last and last.detail == detail and last.successful == successful:
            last.write({'successful': successful})  # refresh last check time
            return
        history.create(dict(config_id=config, channel=channel, detail=detail, successful=successful))
        history.search(domain, offset=40).unlink()
        _logger.info('Till %s %s: %s', config, channel, detail)


class PosConfig(models.Model):
    _inherit = 'pos.config'

    # A restored database may run on a different till. Never store its prefix.
    sync_receipt_code = fields.Char(compute='_compute_sync_receipt_code')

    def _compute_sync_receipt_code(self):
        assigned = os.getenv('POS_SYNC_CONFIG') if os.getenv('POS_SYNC_ROLE') == 'till' else None
        for config in self:
            config.sync_receipt_code = (
                f'POS{config.id:02d}' if config.id and str(config.id) == assigned else False
            )

    def till_sync_status(self, details=False):
        self.ensure_one()
        if not self.env.user.has_group('point_of_sale.group_pos_user'):
            raise AccessError('POS user required')
        self.check_access('read')
        if (os.getenv('POS_SYNC_ROLE') != 'till' or str(self.id) != os.getenv('POS_SYNC_CONFIG')
                or self.company_id not in self.env.companies):
            return {}
        return self._till_channels(bool(details))

    def _till_channels(self, details):
        queue = self.env['pos.sync.stage'].sudo()
        domain = [('origin', '=', str(self.id))]
        waiting = domain + [('state', 'in', ['pending', 'review'])]
        head = queue.search(waiting, order='id', limit=1)
        count = queue.search_count(waiting) if head else 0
        last = queue.search(domain + [('state', '=', 'sent')], order='write_date desc, id desc', limit=1)
        label, tone, hint = 'Synced', 'success', 'No saved transactions are waiting to upload.'
        if head:
            label, tone, hint = 'Pending', 'warning', 'Waiting for the next automatic upload.'
            if head.state == 'review':
                label, tone, hint = 'Blocked', 'danger', reason(head.message)
            elif head.message:
                label = 'Retrying' if head.message.startswith(('Transport', 'Sync HTTP 5')) else 'Blocked'
                tone = 'warning' if label == 'Retrying' else 'danger'
                hint = reason(head.message) + ' Automatic retries continue.'
            elif head.create_date < fields.Datetime.now() - timedelta(minutes=5):
                label, tone, hint = 'Delayed', 'danger', 'Ask a manager to check the upload job.'
            hint = f'{KINDS[head.kind]} #{head.id} Â· {hint}'
        logs = []
        if details:
            for row in queue.search(domain + [('state', '!=', 'received')], order='write_date desc, id desc', limit=20):
                ref = row.order_id.pos_reference or row.session_id.name or ''
                status = {'sent': 'Sent', 'review': 'Needs review', 'pending': 'Waiting'}[row.state]
                logs.append((row.write_date, f'{KINDS[row.kind]} #{row.id} {ref} Â· {status}'))
            logs.extend((r.write_date, r.detail) for r in self.env['pos.sync.activity'].sudo().search(
                [('config_id', '=', self.id), ('channel', '=', 'Sales')], limit=10))
        return {'sales': dict(label=label, tone=tone, count=count, hint=hint,
                              last=last.write_date, logs=sorted(logs, reverse=True)[:20])}
