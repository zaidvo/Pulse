import os

from odoo import fields, models


class PosConfig(models.Model):
    _inherit = 'pos.config'

    # Read from the server's environment, never stored, so a database restored
    # on another server follows that server's setting. Hidden unless the
    # server sets POS_CASHIER_HIDE_ACTIONS to false.
    hide_till_actions_and_customer = fields.Boolean(compute='_compute_till_restrictions')

    def _compute_till_restrictions(self):
        restricted = os.getenv('POS_CASHIER_HIDE_ACTIONS', '').strip().lower() != 'false'
        for config in self:
            config.hide_till_actions_and_customer = restricted
