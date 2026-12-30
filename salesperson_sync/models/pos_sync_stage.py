import logging

from odoo import api, models

from odoo.addons.central_to_till.models.sync_change import _ensure_uuid

_logger = logging.getLogger(__name__)


class PosOrder(models.Model):
    _inherit = 'pos.order'

    def _sync_extra(self):
        extra = super()._sync_extra()
        person = self.sudo().salesperson_id
        if person:
            extra['salesperson'] = dict(sync_uuid=_ensure_uuid(person), name=person.name[:256])
        return extra


class PosSyncStage(models.Model):
    _inherit = 'pos.sync.stage'

    @api.model
    def _sync_features(self):
        return dict(super()._sync_features(), salesperson=True)

    def _sale_received(self, sale):
        super()._sale_received(sale)
        person = sale.get('salesperson')
        if not person:
            return
        # Eligibility is not checked again: the till sold while it was valid.
        order = self.order_id
        employee = self.env['hr.employee'].sudo().with_context(active_test=False).search([
            ('sync_uuid', '=', person['sync_uuid']), ('company_id', '=', order.company_id.id)])
        if employee:
            order.salesperson_id = employee
            return
        # Deleted on Central. The sale itself must never be lost or held.
        note = f"Salesperson not found on Central: {person['name']}"
        self.message = note
        order.general_note = '\n'.join(filter(None, [order.general_note, note]))
        _logger.warning('Order %s: %s', order.id, note)
