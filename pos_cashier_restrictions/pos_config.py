import os

from odoo import fields, models


class PosConfig(models.Model):
    _inherit = 'pos.config'

    # Never persist the role in a database that may be restored on another host.
    hide_till_actions_and_customer = fields.Boolean(compute='_compute_till_restrictions')

    def _compute_till_restrictions(self):
        restricted = os.getenv('POS_SYNC_ROLE') == 'till'
        for config in self:
            config.hide_till_actions_and_customer = restricted
