from odoo.addons.central_to_till.models.catalog_hooks import initialize_tags


def migrate(cr, version):
    initialize_tags(cr)
