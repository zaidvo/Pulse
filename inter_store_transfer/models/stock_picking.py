import os

from odoo import api, fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    inter_store_transfer_id = fields.Many2one(
        'inter.store.transfer',
        string='Inter-Store Transfer',
        readonly=True,
        copy=False,
        index=True,
    )


class InterStoreTransferMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        ids = super()._visible_menu_ids(debug)
        if os.getenv('POS_SYNC_ROLE') == 'till':
            menu = self.env.ref(
                'inter_store_transfer.menu_inter_store_transfer_root',
                raise_if_not_found=False,
            )
            if menu:
                ids = ids - {menu.id}
        return ids
