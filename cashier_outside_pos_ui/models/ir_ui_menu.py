from odoo import api, models

CASHIER_MENUS = ('point_of_sale.menu_point_root', 'point_of_sale.menu_pos_dashboard')


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        ids = super()._visible_menu_ids(debug)
        if not self.env.user._is_pos_cashier():
            return ids
        allowed = {self.env.ref(xmlid).id for xmlid in CASHIER_MENUS}
        return ids & allowed
