from odoo import fields, models


class PosOrder(models.Model):
    _inherit = 'pos.order'

    # Optional details typed by the cashier with Customer Info on the payment
    # screen. Plain text, never a contact record, so tills create nothing that
    # central would need to match. The screen limits them to 20 characters
    # and 11 digits.
    contact_name = fields.Char('Name', copy=False)
    contact_phone = fields.Char('Phone', copy=False)
