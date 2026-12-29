from odoo import api, fields, models


class PosOrder(models.Model):
    _inherit = 'pos.order'

    salesperson_id = fields.Many2one(
        'hr.employee',
        string="Salesperson",
        index=True,
        copy=False,
        help="Employee assigned as salesperson for this POS order.",
    )

    @api.model
    def _load_pos_data_fields(self, config_id):
        fields_list = super()._load_pos_data_fields(config_id)
        if fields_list and 'salesperson_id' not in fields_list:
            fields_list = [*fields_list, 'salesperson_id']
        return fields_list
