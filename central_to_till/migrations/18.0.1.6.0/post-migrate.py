from odoo.addons.central_to_till.models.tax_sync import initialize_taxes


def migrate(cr, version):
    initialize_taxes(cr)
