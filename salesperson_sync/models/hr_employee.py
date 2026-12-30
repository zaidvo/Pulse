import uuid

from odoo import api, fields, models

from odoo.addons.central_to_till.models.sync_change import _ensure_uuid


def initialize_employees(cr):
    """Give employees that existed before this addon their sync UUID.

    Tills are restored from a Central backup, so a copied employee keeps its ID
    and creation time. Deriving the UUID from both gives the same person the
    same UUID in each database, whichever installs this addon first.
    """
    cr.execute("SELECT id, create_date FROM hr_employee WHERE sync_uuid IS NULL")
    for ident, created in cr.fetchall():
        stamp = created.isoformat() if created else ''
        key = uuid.uuid5(uuid.NAMESPACE_URL, f'salesperson_sync/hr.employee/{ident}/{stamp}')
        cr.execute('UPDATE hr_employee SET sync_uuid = %s WHERE id = %s', (str(key), ident))


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    sync_uuid = fields.Char(copy=False, readonly=True, index=True, groups='hr.group_hr_user')

    _sql_constraints = [
        ('salesperson_sync_uuid_unique', 'unique(sync_uuid)', 'Employee sync UUID must be unique.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        return super().create(vals_list)

    @api.model
    def _sync_salespeople(self, company_id):
        """Everyone a till of this company may choose. Nothing private is sent."""
        people = self.with_context(active_test=True).search([
            ('company_id', '=', company_id), ('eligible_for_commission', '=', True)], order='id')
        return [dict(sync_uuid=_ensure_uuid(p), name=p.name) for p in people]
