"""HTTPS Bearer-authenticated Central -> Till catalog pull endpoint."""
import json
import os

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request
from werkzeug.exceptions import Forbidden

from ..models.idempotency_guards import validate_devices_config
from ..models.sync_change import sync_role


class CentralToTillController(http.Controller):
    def _device(self):
        if (sync_role() != 'central'
                or not request.httprequest.headers.get('Authorization', '').startswith('Bearer ')):
            raise Forbidden()
        try:
            devices = validate_devices_config()
        except UserError:
            raise Forbidden()
        device = devices.get(str(request.env.uid))
        if not device or request.env.user.company_id.id != device['company']:
            raise Forbidden()
        return device

    @http.route('/api/sync/v1/catalog/changes', type='http', auth='bearer', methods=['GET'])
    def catalog_changes(self, since='0', limit='100', **kwargs):
        device = self._device()
        # Old tills interpret a missing variant quantity as zero and adjust stock.
        if kwargs.get('catalog_only') != '1':
            return request.make_json_response(
                {'error': 'Upgrade central_to_till on the till to 18.0.1.2.0'}, status=409
            )
        if kwargs.get('tax_uuid') != '1':
            return request.make_json_response(
                {'error': 'Upgrade the till to 18.0.1.6.0 for tax synchronization'}, status=409
            )
        try:
            since_int = max(0, int(since))
            limit_int = min(200, max(1, int(limit)))
        except (TypeError, ValueError):
            return request.make_json_response({'error': 'invalid since or limit'}, status=400)

        result = request.env['central.sync.change'].sudo()._build_changes_response(
            device, since_version=since_int, limit=limit_int
        )
        return request.make_json_response(result, headers=[('Cache-Control', 'no-store')])
