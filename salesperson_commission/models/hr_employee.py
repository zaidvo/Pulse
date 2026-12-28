from odoo import api, fields, models
from odoo.osv.expression import AND


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    eligible_for_commission = fields.Boolean(
        string="Eligible for Commission",
        default=False,
    )


class HrEmployeePublic(models.Model):
    _name = 'hr.employee.public'
    _inherit = ['hr.employee.public', 'pos.load.mixin']

    eligible_for_commission = fields.Boolean(
        string="Eligible for Commission",
        readonly=True,
    )

    @api.model
    def _load_pos_data_fields(self, config_id):
        return ['id', 'name', 'eligible_for_commission']

    @api.model
    def _load_pos_data_domain(self, data):
        config = self.env['pos.config'].browse(data['pos.config']['data'][0]['id'])
        return AND([
            self._check_company_domain(config.company_id),
            [('eligible_for_commission', '=', True)],
        ])
