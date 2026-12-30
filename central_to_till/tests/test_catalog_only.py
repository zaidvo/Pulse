import os
from unittest.mock import mock_open, patch
from uuid import uuid4

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCatalogOnly(TransactionCase):
    def setUp(self):
        super().setUp()
        role = patch.dict(os.environ, POS_SYNC_ROLE='central')
        role.start()
        self.addCleanup(role.stop)
        self.config = self.env['pos.config'].search([('company_id', '=', self.env.company.id)], limit=1)
        if not self.config:
            self.config = self.env['pos.config'].create({'name': 'Catalog test'})
        self.location = self.config.picking_type_id.default_location_src_id
        self.device = dict(config=self.config.id, company=self.env.company.id)
        self.changes = self.env['central.sync.change']
        self.since = self.changes.search([], order='id desc', limit=1).id or 0
        self.product = self.env['product.product'].create({
            'name': 'Catalog-only test', 'is_storable': True, 'available_in_pos': True,
            'list_price': 25,
        })

    def _poll(self, responses, status=200):
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id),
                        POS_SYNC_URL='https://central.invalid'), \
                patch('odoo.addons.central_to_till.models.sync_change.open',
                      mock_open(read_data='test'), create=True), \
                patch.object(type(self.changes), '_pull_salespeople', lambda self: 0, create=True), \
                patch('requests.get') as get:
            get.return_value.status_code = status
            get.return_value.json.side_effect = responses
            count = self.changes._pull_once()
            return count, [call.kwargs['params']['since'] for call in get.call_args_list]

    def test_catalog_status_and_sanitized_history(self):
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id)):
            def status():
                return self.config.till_sync_status(True)['catalog']
            self._poll([], status=401)
            self.assertIn('API key', status()['hint'])
            self._poll([dict(changes=[], has_more=True)] * 5)
            self.assertEqual(status()['label'], 'Updating')
            self._poll([dict(changes=[], has_more=False)])
            self.assertEqual(status()['label'], 'Current')
            item = dict(model='product.template', version=33, sync_uuid=str(uuid4()),
                        operation='upsert', data=dict(name='Tea', standard_price=98765))
            self.env['till.sync.log']._log_received(item, 'failed', 'SKU: private detail')
            errors = self.env['central.sync.error']
            errors._record_failure(item, 'SKU: private detail')
            self.assertEqual(status()['label'], 'Retrying')
            for _ in range(4):
                errors._record_failure(item, 'SKU: private detail')
            result = status()
            self.assertEqual(result['label'], 'Failed')
            self.assertEqual(result['count'], 1)
            self.assertIn('Tea', str(result))
            self.assertNotIn('98765', str(result))
            self.assertNotIn('private detail', str(result))

    def test_banner_revision_only_advances_for_applied_changes(self):
        cfg = self.config
        self.assertEqual(cfg.till_catalog_revision, 0)
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(cfg.id)):
            cfg.invalidate_recordset(['till_catalog_revision'])
            baseline = cfg.till_catalog_revision
            self.assertGreater(baseline, 0)
            page = dict(changes=[], latest_version=501, has_more=False)
            with patch.object(type(cfg), '_notify') as notify:
                self._poll([page])
                notify.assert_not_called()
                item = dict(model='product.tag', operation='upsert', version=502,
                            sync_uuid=str(uuid4()), data={})
                page.update(changes=[item], latest_version=502)
                with self.assertLogs('odoo.addons.central_to_till.models.sync_change', level='ERROR'):
                    self.assertEqual(self._poll([page])[0], 0)
                notify.assert_not_called()
                cfg.invalidate_recordset(['till_catalog_revision'])
                self.assertEqual(cfg.till_catalog_revision, baseline)
                item['data'] = dict(name='Banner test', color='#123456', sequence=1)
                self.assertEqual(self._poll([page])[0], 1)
                self.assertGreater(cfg.till_catalog_revision, baseline)
                notify.assert_called_once_with('TILL_CATALOG_UPDATED', {'revision': cfg.till_catalog_revision})

    def test_restored_snapshot_and_gap(self):
        icp = self.env['ir.config_parameter'].sudo()
        key = 'central_to_till.last_version'
        icp.set_param(key, False)
        baseline = self.changes.search([], order='id desc', limit=1).id
        self.assertTrue(baseline)
        # Capture a real response, then roll the database back to backup time.
        with self.env.cr.savepoint() as snapshot:
            self.product.product_tmpl_id.write({'list_price': 42})
            response = self.changes._build_changes_response(self.device, baseline)
            snapshot.rollback()
        self.assertEqual(self.product.list_price, 25)
        latest = response['latest_version']
        self.assertGreater(latest, baseline)
        response['has_more'] = True
        empty = dict(changes=[], latest_version=latest, has_more=False)
        self.assertEqual(self._poll([response, empty]), (1, [baseline, latest]))
        self.assertEqual(self.product.list_price, 42)
        self.assertEqual(icp.get_param(key), str(latest))
        self.assertEqual(self._poll([empty]), (0, [latest]))

    def test_first_request_failure_keeps_snapshot(self):
        icp = self.env['ir.config_parameter'].sudo()
        key = 'central_to_till.last_version'
        icp.set_param(key, False)
        baseline = self.changes.search([], order='id desc', limit=1).id
        self.assertEqual(self._poll([], status=401), (0, [baseline]))
        self.assertEqual(icp.get_param(key), str(baseline))

    def test_empty_snapshot_and_explicit_zero(self):
        icp = self.env['ir.config_parameter'].sudo()
        key = 'central_to_till.last_version'
        icp.set_param(key, False)
        self.changes.search([]).unlink()
        empty = dict(changes=[], latest_version=0, has_more=False)
        self.assertEqual(self._poll([empty]), (0, [0]))
        self.assertEqual(icp.get_param(key), '0')
        self.product.product_tmpl_id.write({'list_price': 43})
        self.assertTrue(self.changes.search_count([]))
        self.assertEqual(self._poll([empty]), (0, [0]))

    def test_old_quant_and_product_payloads(self):
        p = self.product
        self.env['stock.quant']._update_available_quantity(p, self.location, 7)
        historical = self.changes.create({
            'model_name': 'stock.quant', 'record_uuid': p.sync_uuid, 'res_id': p.id,
        })
        response = self.changes._build_changes_response(self.device, self.since)
        self.assertEqual(response['latest_version'], historical.id)
        self.assertNotIn('stock.quant', [item['model'] for item in response['changes']])
        item = next(row for row in response['changes']
                    if row['sync_uuid'] == p.product_tmpl_id.sync_uuid)
        self.assertNotIn('qty_available', item['data']['variants'][0])
        item['data']['variants'][0]['qty_available'] = 200
        item['data']['list_price'] = 51
        with patch.dict(os.environ, POS_SYNC_ROLE='till', POS_SYNC_CONFIG=str(self.config.id)):
            changes = self.changes.with_context(central_to_till_applying=True)
            changes._apply_change(item)
            changes._apply_change(dict(model='stock.quant', sync_uuid=p.sync_uuid,
                                       operation='upsert', data={'qty_available': 300}))
            self.assertEqual(p.list_price, 51)
            self.assertEqual(p.qty_available, 7)
            self.assertNotIn('effective_qty_available', p._fields)
            menu = self.env.ref('central_to_till.menu_central_stock_alert')
            self.assertNotIn(menu.id, self.env['ir.ui.menu']._visible_menu_ids())

    def test_alerts_only_on_central_without_stock_export(self):
        p = self.product
        quant = self.env['stock.quant'].with_context(central_stock_origin='TEST01')
        alerts = self.env['central.stock.alert']
        domain = [('product_id', '=', p.id), ('state', '=', 'open')]
        quant._update_available_quantity(p, self.location, -2)
        alert = alerts.search(domain)
        self.assertEqual((alert.quantity, alert.origin_device), (-2, 'TEST01'))
        quant._update_available_quantity(p, self.location, 2)
        self.assertEqual(alert.state, 'resolved')
        with patch.dict(os.environ, POS_SYNC_ROLE='till'):
            quant._update_available_quantity(p, self.location, -1)
            self.assertFalse(alerts.search(domain))
        self.assertFalse(self.changes.search([('id', '>', self.since), ('model_name', '=', 'stock.quant')]))

    def test_first_link_and_replay(self):
        original = self.product.product_tmpl_id
        original.default_code = 'SHARED'
        original.sync_linked = False
        data = self.changes._serialize_product_template(original, self.env.company)
        data['sync_uuid'] = str(uuid4())
        data['variants'][0]['sync_uuid'] = str(uuid4())
        item = dict(model='product.template', operation='upsert', sync_uuid=data['sync_uuid'], data=data)
        with patch.dict(os.environ, POS_SYNC_ROLE='till'):
            sync = self.changes.with_context(central_to_till_applying=True)
            sync._apply_change(item)
            data.update(name='Renamed', list_price=39)
            sync._apply_change(item)
            new = original.search([('sync_uuid', '=', item['sync_uuid'])])
            self.assertEqual(original, new)
            self.assertTrue(original.sync_linked)
            self.assertEqual((new.name, new.list_price), ('Renamed', 39))
            self.assertEqual(new.product_variant_id.sync_uuid, data['variants'][0]['sync_uuid'])
            data['variants'][0]['sync_uuid'] = str(uuid4())
            with self.assertRaises(UserError), self.env.cr.savepoint():
                sync._apply_change(item)
            item['sync_uuid'] = data['sync_uuid'] = str(uuid4())
            with self.assertRaises(UserError), self.env.cr.savepoint():
                sync._apply_change(item)

    def test_barcode_and_conflicts(self):
        tmpl = self.product.product_tmpl_id
        tmpl.sync_linked = False
        self.product.barcode = 'LINK22'
        other = self.env['product.template'].create(dict(name='Other', sync_linked=False))
        other.product_variant_id.default_code = 'OTHER22'
        data = self.changes._serialize_product_template(tmpl, self.env.company)
        self.assertEqual(data['variants'][0]['barcode'], 'LINK22')
        self.assertEqual(other.product_variant_id.default_code, 'OTHER22')
        key = data['sync_uuid'] = str(uuid4())
        data['variants'][0]['sync_uuid'] = str(uuid4())
        sync = self.changes.with_context(central_to_till_applying=True)
        with patch.dict(os.environ, POS_SYNC_ROLE='till'):
            data['default_code'] = 'OTHER22'
            with self.assertRaises(UserError), self.env.cr.savepoint():
                sync._apply_product_template('upsert', key, data)
            data['default_code'] = False
            sync._apply_product_template('upsert', key, data)
            self.assertEqual(tmpl.sync_uuid, key)
            self.assertFalse(other.sync_linked)

    def test_size_creation_then_assignment_and_replay(self):
        size = self.env['product.attribute'].create(dict(
            name='Shirt size', create_variant='always', display_type='select', sequence=17))
        values = self.env['product.attribute.value']
        sizes = values.create([dict(attribute_id=size.id, name=n) for n in ('S', 'L')])
        shirt, other = self.env['product.template'].create([
            dict(name=name, available_in_pos=True, attribute_line_ids=[(0, 0, {
                'attribute_id': size.id, 'value_ids': [(6, 0, sizes.ids)],
            })]) for name in ('Black shirt', 'White shirt')
        ])
        baseline = self.changes.search([], order='id desc', limit=1).id
        original = shirt.product_variant_ids.ids
        with self.env.cr.savepoint() as snapshot:
            xxl = values.create(dict(attribute_id=size.id, name='XXL', sequence=23))
            key = xxl.sync_uuid
            created = self.changes._build_changes_response(self.device, baseline)
            shirt.write({'attribute_line_ids': [(1, shirt.attribute_line_ids.id, {
                'value_ids': [(4, xxl.id)],
            })]})
            assigned = self.changes._build_changes_response(self.device, created['latest_version'])
            expected = shirt.product_variant_ids.mapped('sync_uuid')
            snapshot.rollback()

        self.env['ir.config_parameter'].sudo().set_param('central_to_till.last_version', str(baseline))
        self.assertEqual(self._poll([created]), (1, [baseline]))
        local = values.search([('sync_uuid', '=', key)])
        self.assertEqual(local.name, 'XXL')
        self.assertEqual((size.display_type, size.sequence), ('select', 17))
        self.assertEqual(shirt.product_variant_ids.ids, original)
        self.assertNotIn(local, shirt.attribute_line_ids.value_ids)
        self.assertEqual(self._poll([assigned]), (1, [created['latest_version']]))
        self.assertIn(local, shirt.attribute_line_ids.value_ids)
        self.assertNotIn(local, other.attribute_line_ids.value_ids)
        self.assertEqual(len(other.product_variant_ids), 2)
        self.assertEqual(len(expected), 3)
        self.assertCountEqual(shirt.product_variant_ids.mapped('sync_uuid'), expected)
        ids = shirt.product_variant_ids.ids
        self.assertTrue(set(original).issubset(ids))
        self.assertEqual(self._poll([assigned])[0], 1)
        self.assertEqual(shirt.product_variant_ids.ids, ids)
        self.assertEqual(local.sequence, 23)
        self.assertEqual((size.display_type, size.sequence), ('select', 17))

    def test_shared_tag_edits_and_deletion(self):
        Tag = self.env['product.tag']
        first = self.product.product_tmpl_id
        second = self.env['product.template'].create(dict(name='Second shirt', available_in_pos=True))
        baseline = self.changes.search([], order='id desc', limit=1).id
        self.env['ir.config_parameter'].sudo().set_param('central_to_till.last_version', str(baseline))
        pages = []

        def capture():
            since = pages[-1]['latest_version'] if pages else baseline
            pages.append(self.changes._build_changes_response(self.device, since))

        with self.env.cr.savepoint() as snapshot:
            tag = Tag.create(dict(name='Probe Summer', color='#112233'))
            key = tag.sync_uuid
            (first | second).write({'product_tag_ids': [(6, 0, tag.ids)]})
            capture()
            tag.color = '#445566'
            capture()
            tag.write(dict(name='Probe Winter', sequence=23))
            capture()
            first.list_price = 47
            capture()
            tag.unlink()
            capture()
            snapshot.rollback()
        initial, color, rename, refresh, deleted = pages
        self.assertEqual(self._poll([initial])[0], 3)
        local = Tag.search([('sync_uuid', '=', key)])
        self.assertEqual(local.name, 'Probe Summer')
        self.assertEqual(self._poll([color])[0], 1)
        self.assertEqual(local.color, '#445566')
        for page in [rename, rename, refresh]:
            self.assertEqual(self._poll([page])[0], 1)
            self.assertEqual(first.product_tag_ids, local)
            self.assertEqual(second.product_tag_ids, local)
            self.assertEqual((local.name, local.sequence), ('Probe Winter', 23))
            self.assertFalse(Tag.search([('name', '=', 'Probe Summer')]))
        self.assertEqual(first.list_price, 47)
        for page in [deleted, deleted, refresh]:
            self.assertEqual(self._poll([page])[0], 1)
            self.assertFalse(first.product_tag_ids | second.product_tag_ids)
            self.assertFalse(Tag.search([('sync_uuid', '=', key)]))

    def test_packaging_barcode_preserves_stock_move(self):
        Pack = self.env['product.packaging']
        pack = Pack.create(dict(name='Pack of 6', product_id=self.product.id, qty=6, barcode='PACK10002'))
        move = self.env['stock.move'].create(dict(
            name='Packaging probe', product_id=self.product.id, product_uom=self.product.uom_id.id,
            product_uom_qty=6, product_packaging_id=pack.id, location_id=self.location.id,
            location_dest_id=self.env.ref('stock.stock_location_customers').id))
        baseline = self.changes.search([], order='id desc', limit=1).id
        self.env['ir.config_parameter'].sudo().set_param('central_to_till.last_version', str(baseline))
        key = pack.sync_uuid
        with self.env.cr.savepoint() as snapshot:
            pack.name = 'Box of 6'
            rename = self.changes._build_changes_response(self.device, baseline)
            pack.barcode = 'PACK10003'
            edited = self.changes._build_changes_response(self.device, rename['latest_version'])
            snapshot.rollback()
        for page in [rename, edited, edited]:
            self.assertEqual(self._poll([page])[0], 1)
            self.env.invalidate_all()
            self.assertEqual(self.product.packaging_ids, pack)
            self.assertEqual(move.product_packaging_id, pack)
            self.assertEqual((pack.name, pack.qty, pack.sync_uuid), ('Box of 6', 6, key))
            self.assertEqual(pack.barcode, 'PACK10002' if page is rename else 'PACK10003')
        self.assertFalse(Pack.search([('barcode', '=', 'PACK10002')]))
        self.assertEqual(Pack.search([('barcode', '=', 'PACK10003')]), pack)
        item = edited['changes'][0]
        item['data']['variants'][0]['packagings'] = []
        with patch.dict(os.environ, POS_SYNC_ROLE='till'):
            with self.assertRaisesRegex(UserError, 'referenced packaging'), self.env.cr.savepoint():
                self.changes.with_context(central_to_till_applying=True)._apply_change(item)
        self.assertEqual(move.product_packaging_id, pack)

    def test_tax_creation_assignment_and_rate_change(self):
        Tax = self.env['account.tax']
        tmpl = self.product.product_tmpl_id
        baseline = self.changes.search([], order='id desc', limit=1).id
        self.env['ir.config_parameter'].sudo().set_param('central_to_till.last_version', str(baseline))
        with self.env.cr.savepoint() as snapshot:
            sale, purchase = Tax.create([
                dict(name='Sync 18', amount=18, type_tax_use='sale', price_include_override='tax_excluded'),
                dict(name='Buy 18', amount=18, type_tax_use='purchase', price_include_override='tax_included'),
            ])
            keys = (sale.sync_uuid, purchase.sync_uuid)
            tmpl.write({'taxes_id': [(6, 0, sale.ids)], 'supplier_taxes_id': [(6, 0, purchase.ids)]})
            initial = self.changes._build_changes_response(self.device, baseline)
            sale.write({'amount': 20, 'name': 'Sync 20'})
            edited = self.changes._build_changes_response(self.device, initial['latest_version'])
            tmpl.write({'taxes_id': [(5, 0, 0)]})
            removed = self.changes._build_changes_response(self.device, edited['latest_version'])
            snapshot.rollback()
        self.assertEqual([x['model'] for x in initial['changes']],
                         ['account.tax', 'account.tax', 'product.template'])
        applied = self._poll([initial])[0]
        for item in initial['changes'][:2]:
            current = Tax.search([('sync_uuid', '=', item['sync_uuid'])])
            for name, value in self.changes._serialize_tax(current).items():
                self.assertEqual(value, item['data'][name], name)
        self.assertEqual(applied, 3)
        local = tmpl.taxes_id
        self.assertEqual((local.sync_uuid, tmpl.supplier_taxes_id.sync_uuid), keys)
        self.assertTrue(tmpl.supplier_taxes_id.price_include)
        self.assertEqual(local.compute_all(100)['total_included'], 118)
        self.assertEqual(self._poll([initial])[0], 3)
        self.assertEqual(Tax.search_count([('sync_uuid', 'in', list(keys))]), 2)
        self.assertEqual([x['model'] for x in edited['changes']], ['account.tax'])
        self.assertEqual(self._poll([edited])[0], 1)
        self.assertEqual(tmpl.taxes_id, local)
        self.assertEqual(local.compute_all(100)['total_included'], 120)
        self.assertEqual(self._poll([removed])[0], 1)
        self.assertFalse(tmpl.taxes_id)
        self.assertEqual(tmpl.supplier_taxes_id.sync_uuid, keys[1])

    def test_product_before_tax_event_and_archive(self):
        tmpl = self.product.product_tmpl_id
        account = self.env['account.account'].search([
            ('company_ids', 'in', [self.env.company.id]), ('account_type', '=', 'liability_current'),
        ], limit=1)
        self.assertTrue(account)
        baseline = self.changes.search([], order='id desc', limit=1).id
        self.env['ir.config_parameter'].sudo().set_param('central_to_till.last_version', str(baseline))
        with self.env.cr.savepoint() as snapshot:
            tmpl.name = 'Earlier product event'
            tax = self.env['account.tax'].create(dict(name='Inline fixed', amount_type='fixed', amount=3))
            tax.invoice_repartition_line_ids.filtered(lambda l: l.repartition_type == 'tax').account_id = account
            tmpl.taxes_id = tax
            first = self.changes._build_changes_response(self.device, baseline, limit=1)
            later = self.changes._build_changes_response(self.device, first['latest_version'])
            tax.active = False
            archive = self.changes._build_changes_response(self.device, later['latest_version'])
            snapshot.rollback()
        self.assertEqual(first['changes'][0]['model'], 'product.template')
        first['has_more'] = False
        self.assertEqual(self._poll([first])[0], 1)
        local = tmpl.taxes_id
        self.assertEqual(local.compute_all(100)['total_included'], 103)
        self.assertEqual(local.invoice_repartition_line_ids.account_id, account)
        self.assertEqual(self._poll([later])[0], len(later['changes']))
        self.assertEqual(tmpl.taxes_id, local)
        self.assertEqual(self._poll([archive])[0], len(archive['changes']))
        self.assertFalse(local.active)

    def test_missing_tax_does_not_clear_existing_assignment(self):
        tmpl = self.product.product_tmpl_id
        original = self.env['account.tax'].create(dict(name='Existing 18', amount=18))
        tmpl.taxes_id = original
        data = self.changes._serialize_product_template(tmpl, self.env.company)
        spec = data['taxes'][0]
        spec.update(name='Different 18', sync_uuid=str(uuid4()), group='Unknown group')
        item = dict(model='product.template', operation='upsert', version=501,
                    sync_uuid=tmpl.sync_uuid, data=data)
        page = dict(changes=[item], latest_version=501, has_more=False)
        with self.assertLogs('odoo.addons.central_to_till.models.sync_change', level='ERROR'):
            self.assertEqual(self._poll([page])[0], 0)
        self.assertEqual(tmpl.taxes_id, original)
        error = self.env['central.sync.error'].search([('record_uuid', '=', tmpl.sync_uuid)])
        self.assertIn('Unknown group', error.last_error)
        spec.pop('sync_uuid')
        with self.assertRaisesRegex(UserError, 'legacy tax'):
            self.changes._match_taxes([spec], self.env.company, 'sale')

    def test_distinct_prices_for_identical_labels(self):
        lines = []
        for _ in range(2):
            attr = self.env['product.attribute'].create(dict(name='Size'))
            values = self.env['product.attribute.value'].create([
                dict(name=n, attribute_id=attr.id) for n in ('L', 'XL')])
            lines.append((0, 0, dict(attribute_id=attr.id, value_ids=[(6, 0, values.ids)])))
        shirt = self.env['product.template'].create(dict(
            name='Two sizes', list_price=25, available_in_pos=True, attribute_line_ids=lines))
        opts = shirt.attribute_line_ids.product_template_value_ids.filtered(lambda v: v.name == 'XL')
        baseline = self.changes.search([], order='id desc', limit=1).id
        self.env['ir.config_parameter'].sudo().set_param('central_to_till.last_version', str(baseline))
        with self.env.cr.savepoint() as snapshot:
            opts[0].price_extra = 5
            opts[1].price_extra = 10
            page = self.changes._build_changes_response(self.device, baseline)
            snapshot.rollback()
        item = page['changes'][0]
        data = item['data']
        self.assertEqual(data['price_extras_by_uuid'], {
            opts[0].product_attribute_value_id.sync_uuid: 5,
            opts[1].product_attribute_value_id.sync_uuid: 10,
        })
        self.assertEqual(self._poll([page])[0], 1)
        self.assertEqual(opts.mapped('price_extra'), [5, 10])
        self.assertCountEqual(shirt.product_variant_ids.mapped('lst_price'), [25, 30, 35, 40])
        sync = self.changes.with_context(central_to_till_applying=True)
        with patch.dict(os.environ, POS_SYNC_ROLE='till'):
            data['price_extras_by_uuid'] = {}
            sync._apply_change(item)
            self.assertEqual(opts.mapped('price_extra'), [0, 0])
            data.pop('price_extras_by_uuid')
            with self.assertRaisesRegex(UserError, 'Ambiguous legacy'), self.env.cr.savepoint():
                sync._apply_change(item)
            self.assertEqual(opts.mapped('price_extra'), [0, 0])

    def test_variant_prices_after_renames_and_removal(self):
        size = self.env['product.attribute'].create({'name': 'Shirt size'})
        sizes = self.env['product.attribute.value'].create([
            dict(attribute_id=size.id, name=n) for n in ('S', 'L', 'XXL')])
        shirt = self.env['product.template'].create(dict(
            name='Test shirt', list_price=25, available_in_pos=True,
            attribute_line_ids=[(0, 0, dict(attribute_id=size.id, value_ids=[(6, 0, sizes.ids)]))]))
        options = shirt.attribute_line_ids.product_template_value_ids
        large = options.filtered(lambda v: v.name == 'L')
        xxl = options.filtered(lambda v: v.name == 'XXL')
        variants = shirt.product_variant_ids
        original = {v.sync_uuid: v.product_template_attribute_value_ids.id for v in variants}
        baseline = self.changes.search([], order='id desc', limit=1).id
        self.env['ir.config_parameter'].sudo().set_param('central_to_till.last_version', str(baseline))
        responses = []

        def capture():
            since = responses[-1]['latest_version'] if responses else baseline
            page = self.changes._build_changes_response(self.device, since)
            self.assertTrue(page['changes'])
            responses.append(page)

        with self.env.cr.savepoint() as snapshot:
            large.price_extra = 5
            xxl.price_extra = 10
            capture()
            size.name = 'Fit'
            capture()
            sizes[2].name = '2XL'
            capture()
            xxl.price_extra = 12
            capture()
            xxl.price_extra = 0
            capture()
            snapshot.rollback()

        # First page simulates a queued snapshot from an older Central.
        responses[0]['changes'][0]['data'].pop('price_extras_by_uuid')
        for i, (page, extra) in enumerate(zip(responses, [10, 10, 10, 12, 0])):
            self.assertEqual(self._poll([page])[0], len(page['changes']))
            self.assertEqual(size.name, 'Fit' if i >= 1 else 'Shirt size')
            self.assertEqual(xxl.name, '2XL' if i >= 2 else 'XXL')
            self.assertEqual({v.sync_uuid: v.product_template_attribute_value_ids.id
                              for v in shirt.product_variant_ids}, original)
            for v in variants:
                option = v.product_template_attribute_value_ids
                self.assertEqual(v.lst_price, 25 + {large.id: 5, xxl.id: extra}.get(option.id, 0))

    def test_category_attribute_and_variant_identity(self):
        sync = self.changes.with_context(central_to_till_applying=True)
        with patch.dict(os.environ, POS_SYNC_ROLE='till'):
            first, second = [sync._find_or_create_pos_category(str(uuid4()), 'Same') for _ in range(2)]
            self.assertNotEqual(first, second)
            a, b = [sync._find_or_create_attribute(str(uuid4()), 'Same') for _ in range(2)]
            self.assertNotEqual(a, b)
            values = [str(uuid4()), str(uuid4())]
            variants = [str(uuid4()), str(uuid4())]
            data = dict(name='New shirt', pos_categories=[dict(sync_uuid=second.sync_uuid, name='Same')],
                        attribute_lines=[dict(attr_sync_uuid=b.sync_uuid, attr_name='Same',
                                              values=[dict(val_sync_uuid=v, name=n)
                                                      for v, n in zip(values, ['S', 'L'])])],
                        variants=[dict(sync_uuid=u, value_uuids=[v]) for u, v in zip(variants, values)])
            key = str(uuid4())
            sync._apply_product_template('upsert', key, data)
            sync._apply_product_template('upsert', key, data)
            tmpl = self.env['product.template'].search([('sync_uuid', '=', key)])
            self.assertEqual(tmpl.pos_categ_ids, second)
            self.assertCountEqual(tmpl.product_variant_ids.mapped('sync_uuid'), variants)
            self.assertEqual(tmpl.attribute_line_ids.attribute_id, b)
