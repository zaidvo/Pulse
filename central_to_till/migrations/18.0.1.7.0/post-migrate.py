from odoo.addons.central_to_till.models.catalog_hooks import initialize_packaging


def migrate(cr, version):
    initialize_packaging(cr)
