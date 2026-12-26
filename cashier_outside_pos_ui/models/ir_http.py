"""Keep cashiers out of other apps' screens. POS functionality is not restricted."""
import logging
from urllib.parse import urlencode

from werkzeug.exceptions import abort

from odoo import models
from odoo.exceptions import AccessError
from odoo.http import request

_logger = logging.getLogger(__name__)

ALLOWED_ACTIONS = (
    'point_of_sale.action_pos_config_kanban',
    'point_of_sale.action_client_pos_menu',
    'point_of_sale.res_partner_action_edit_pos',
    'point_of_sale.sale_details_report',
    'account.account_invoices',
)
ALLOWED_REPORTS = ('point_of_sale.report_saledetails', 'account.report_invoice')
VIEW_MODELS = {'pos.config', 'res.partner', 'sale.order'}
SCREEN_METHODS = {'web_read', 'web_search_read', 'web_read_group', 'export_data'}
PRIVATE_PREFIXES = ('pos.order', 'pos.payment', 'product.')


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    @classmethod
    def _pre_dispatch(cls, rule, args):
        super()._pre_dispatch(rule, args)
        uid = request.env.uid or request.session.uid
        if not uid:
            return
        user = request.env['res.users'].sudo().browse(uid)
        debug_blocked = False
        if user._is_debug_restricted() and request.session.debug:
            request.session.debug = ''
            debug_blocked = True
            _logger.warning('Debug mode blocked: uid=%s path=%s', uid, request.httprequest.path)
        if user._is_pos_cashier():
            path = request.httprequest.path
            if not cls._cashier_allowed(path):
                _logger.warning('Cashier blocked: uid=%s path=%s', uid, path)
                raise AccessError('You do not have access to this page.')
        if (debug_blocked
                and request.httprequest.method == 'GET'
                and rule.endpoint.routing.get('type') == 'http'
                and 'debug' in request.httprequest.args):
            params = request.httprequest.args.copy()
            params.pop('debug', None)
            query = urlencode(params, doseq=True)
            target = f'{request.httprequest.path}?{query}' if query else request.httprequest.path
            abort(request.redirect(target))

    @classmethod
    def _cashier_allowed(cls, path):
        if path.startswith(('/json', '/web/export', '/my')):
            return False
        if path.startswith('/report/') and not path.startswith('/report/barcode'):
            if path == '/report/download':
                target = request.get_http_params().get('data') or ''
            else:
                target = path
            return any(name in target for name in ALLOWED_REPORTS)
        if path.startswith('/odoo/'):
            # /odoo/m-res.partner or /odoo/res.partner opens a model without any action.
            return not any(
                part.startswith('m-') or ('.' in part and not part.startswith('action-'))
                for part in path.split('/')[2:])
        if path.startswith(('/web/dataset/call_kw', '/web/dataset/call_button')):
            params = request.get_json_data().get('params') or {}
            model = params.get('model') or ''
            method = params.get('method')
            if method == 'get_views':
                return model in VIEW_MODELS
            return not (method in SCREEN_METHODS and model.startswith(PRIVATE_PREFIXES))
        if path in ('/web/action/load', '/web/action/run'):
            params = request.get_json_data().get('params') or {}
            return cls._cashier_action_allowed(params.get('action_id'))
        if path == '/web/action/load_breadcrumbs':
            params = request.get_json_data().get('params') or {}
            return all(cls._cashier_action_allowed(item['action'])
                       for item in params.get('actions') or [] if item.get('action'))
        return True

    @classmethod
    def _cashier_action_allowed(cls, ref):
        env = request.env(su=True)
        try:
            if isinstance(ref, str) and ref.isdigit():
                ref = int(ref)
            if isinstance(ref, int):
                action = env['ir.actions.actions'].browse(ref).exists()
            elif '.' in ref:
                action = env.ref(ref)
            else:
                action = env['ir.actions.actions'].search([('path', '=', ref)], limit=1)
        except (TypeError, ValueError):
            return False
        if not action:
            return False
        data = env['ir.model.data'].search(
            [('model', '=like', 'ir.actions.%'), ('res_id', '=', action.id)])
        return any(d.complete_name in ALLOWED_ACTIONS for d in data)
