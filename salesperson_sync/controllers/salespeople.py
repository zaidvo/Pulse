from odoo import http
from odoo.http import request

from odoo.addons.central_to_till.controllers.catalog_api import CentralToTillController


class SalespeopleController(CentralToTillController):

    @http.route('/api/sync/v1/salespeople', type='http', auth='bearer', methods=['GET'])
    def salespeople(self, **kwargs):
        device = self._device()
        people = request.env['hr.employee'].sudo()._sync_salespeople(device['company'])
        return request.make_json_response(
            {'salespeople': people}, headers=[('Cache-Control', 'no-store')])
