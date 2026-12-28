from odoo import api, models


class PosSession(models.Model):
    _inherit = 'pos.session'

    @api.model
    def _load_pos_data_models(self, config_id):
        data = super()._load_pos_data_models(config_id)
        if 'hr.employee.public' not in data:
            data = [*data, 'hr.employee.public']
        return data

    def _load_pos_data_relations(self, model, response):
        super()._load_pos_data_relations(model, response)
        if model == 'pos.order':
            salesperson_rel = response.get(model, {}).get('relations', {}).get('salesperson_id')
            if salesperson_rel:
                salesperson_rel['relation'] = 'hr.employee.public'
