"""Company-scoped POS tax definitions and product tax references."""
import uuid

from odoo import api, fields, models
from odoo.exceptions import UserError

from .sync_change import _checked_uuid, _ensure_uuid


def initialize_taxes(cr):
    # An older Central and its restored copy can upgrade independently.
    # Only pre-addon rows use the original, immutable creation metadata.
    cr.execute("SELECT id, create_date, company_id FROM account_tax WHERE sync_uuid IS NULL")
    for ident, created, company in cr.fetchall():
        key = uuid.uuid5(uuid.NAMESPACE_URL, f'central_to_till/account.tax/{company}/{ident}/{created}')
        cr.execute("UPDATE account_tax SET sync_uuid = %s WHERE id = %s", (str(key), ident))


TAX_FIELDS = ('name', 'type_tax_use', 'amount', 'amount_type', 'sequence', 'active',
              'include_base_amount', 'is_base_affected', 'tax_scope', 'invoice_label',
              'price_include_override', 'analytic')


class TaxSync(models.Model):
    _inherit = 'account.tax'

    sync_uuid = fields.Char(copy=False, readonly=True, index=True)
    _sql_constraints = [
        ('central_tax_uuid_unique', 'unique(sync_uuid)', 'Tax UUID must be unique.'),
    ]

    def _log_tax(self, operation='upsert'):
        for tax in self:
            self.env['central.sync.change']._log_change(
                'account.tax', _ensure_uuid(tax), operation=operation,
                res_id=tax.id, company_id=tax.company_id.id)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault('sync_uuid', str(uuid.uuid4()))
        taxes = super().create(vals_list)
        taxes._log_tax()
        return taxes

    def write(self, vals):
        result = super().write(vals)
        if set(vals) - {'sync_uuid'}:
            self._log_tax()
        return result

    def unlink(self):
        self._log_tax('delete')
        return super().unlink()


class TaxCatalog(models.Model):
    _inherit = 'central.sync.change'

    @api.model
    def _serialize_tax(self, tax):
        tax = tax.with_company(tax.company_id).with_context(lang='en_US')
        return {
            **{field: tax[field] for field in TAX_FIELDS},
            'sync_uuid': _ensure_uuid(tax),
            'price_include': tax.price_include,
            'country': tax.country_id.code,
            'group': tax.tax_group_id.name,
            'tax_exigibility': tax.tax_exigibility,
            'lines': [{
                'document_type': line.document_type,
                'repartition_type': line.repartition_type,
                'factor_percent': line.factor_percent,
                'account': line.account_id.code,
                'tags': sorted(line.tag_ids.mapped('name')),
                'use_in_tax_closing': line.use_in_tax_closing,
            } for line in tax.invoice_repartition_line_ids | tax.refund_repartition_line_ids],
        }

    @api.model
    def _tax_lines(self, spec, company, country):
        commands = {'invoice_repartition_line_ids': [], 'refund_repartition_line_ids': []}
        for line in spec['lines']:
            vals = {k: line[k] for k in ('document_type', 'repartition_type', 'factor_percent',
                                          'use_in_tax_closing')}
            if line['account']:
                accounts = self.env['account.account'].sudo().with_company(company).search([
                    ('company_ids', 'in', [company.id]), ('code', '=', line['account'])])
                if len(accounts) != 1:
                    raise UserError('Missing or ambiguous tax account %s' % line['account'])
                vals['account_id'] = accounts.id
            tags = []
            for name in line['tags']:
                tag = self.env['account.account.tag'].sudo().with_context(lang='en_US').search([
                    ('name', '=', name), ('applicability', '=', 'taxes'),
                    ('country_id', 'in', [False, country.id])])
                if len(tag) != 1:
                    raise UserError('Missing or ambiguous tax tag %s' % name)
                tags.append(tag.id)
            vals['tag_ids'] = [fields.Command.set(tags)]
            commands[line['document_type'] + '_repartition_line_ids'].append(fields.Command.create(vals))
        return commands

    @api.model
    def _apply_tax(self, op, key, spec, company):
        Tax = self.env['account.tax'].sudo().with_company(company).with_context(
            active_test=False, lang='en_US')
        tax = Tax.search([('sync_uuid', '=', _checked_uuid(key))])
        if tax and tax.company_id != company:
            raise UserError('Tax UUID belongs to a different company')
        if op == 'delete':
            if tax:
                tax.write({'active': False})
            return tax
        if spec['amount_type'] not in ('percent', 'fixed', 'division') or spec['tax_exigibility'] != 'on_invoice':
            raise UserError('Unsupported tax calculation or cash basis tax: %s' % spec['name'])
        country = self.env['res.country'].sudo().search([('code', '=', spec['country'])])
        groups = self.env['account.tax.group'].sudo().with_context(lang='en_US').search([
            ('company_id', '=', company.id), ('name', '=', spec['group']),
            ('country_id', 'in', [False, country.id])])
        if not country or len(groups) != 1:
            raise UserError('Missing country or ambiguous/missing tax group: %s' % spec['group'])
        vals = {field: spec[field] for field in TAX_FIELDS}
        vals.update(country_id=country.id, tax_group_id=groups.id)
        if tax:
            if self._serialize_tax(tax)['lines'] != spec['lines']:
                raise UserError('Tax distribution differs for %s. Check the accounting setup.' % spec['name'])
            tax.write(vals)
        else:
            vals.update(self._tax_lines(spec, company, country))
            tax = Tax.create(dict(vals, sync_uuid=key, company_id=company.id))
        if self._serialize_tax(tax) != spec:
            raise UserError('Local settings could not reproduce tax %s' % spec['name'])
        return tax

    @api.model
    def _match_taxes(self, specs, company, usage):
        Tax = self.env['account.tax'].sudo().with_company(company).with_context(
            active_test=False, lang='en_US')
        ids = []
        for spec in specs or []:
            if spec['type_tax_use'] != usage:
                raise UserError('Incorrect tax use for %s' % spec['name'])
            domain = [('company_id', '=', company.id), ('type_tax_use', '=', usage)]
            if 'sync_uuid' in spec:
                key = _checked_uuid(spec['sync_uuid'])
                tax = Tax.search([('sync_uuid', '=', key)])
                if tax and (tax.company_id != company or tax.type_tax_use != usage):
                    raise UserError('Tax company or use differs for %s' % spec['name'])
                if not tax:
                    # The product can precede its tax event across page boundaries.
                    tax = self._apply_tax('upsert', key, spec, company)
                # Never overwrite a shared tax from a stale product retry.
                if self._serialize_tax(tax) != spec:
                    raise UserError('Tax definition differs for %s. Sync the tax first.' % spec['name'])
            else:
                # Queued legacy snapshots cannot safely create new accounting records.
                tax = Tax.search(domain + [('active', '=', True)] + [
                    (k, '=', spec[k]) for k in ('name', 'amount', 'amount_type')])
                if len(tax) != 1 or tax.price_include != spec['price_include']:
                    raise UserError('Missing or ambiguous legacy tax: %s' % spec['name'])
            ids.append(tax.id)
        return ids
