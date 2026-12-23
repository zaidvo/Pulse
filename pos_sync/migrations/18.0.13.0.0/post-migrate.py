from odoo.addons.pos_sync.tax_identity import initialize_taxes


def migrate(cr, version):
    initialize_taxes(cr)
