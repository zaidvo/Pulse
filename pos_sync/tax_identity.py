"""Stable tax identity shared with the optional central_to_till catalog."""
import uuid

from odoo import api, fields, models


def initialize_taxes(cr):
    # Keep the original catalog migration's UUID namespace for restored copies.
    cr.execute("SELECT id, create_date, company_id FROM account_tax WHERE sync_uuid IS NULL")
    for ident, created, company in cr.fetchall():
        key = uuid.uuid5(uuid.NAMESPACE_URL, f'central_to_till/account.tax/{company}/{ident}/{created}')
        cr.execute("UPDATE account_tax SET sync_uuid = %s WHERE id = %s", (str(key), ident))


class TaxIdentity(models.Model):
    _inherit = 'account.tax'

    sync_uuid = fields.Char(copy=False, readonly=True, index=True)
    _sql_constraints = [
        ('central_tax_uuid_unique', 'unique(sync_uuid)', 'Tax UUID must be unique.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        return super().create(vals_list)


class HistoricOrderTaxes(models.Model):
    _inherit = 'pos.order.line'

    # Archived taxes still belong to completed lines. Odoo reads both relations
    # again at session close to build the sales and tax journal entries.
    tax_ids = fields.Many2many(context={'active_test': False})
    tax_ids_after_fiscal_position = fields.Many2many(context={'active_test': False})
