from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestInterStoreTransfer(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.wh_store_a = cls.env['stock.warehouse'].create({
            'name': 'Store A',
            'code': 'STA',
            'company_id': cls.company.id,
        })
        cls.wh_store_b = cls.env['stock.warehouse'].create({
            'name': 'Store B',
            'code': 'STB',
            'company_id': cls.company.id,
        })
        cls.product = cls.env['product.product'].create({
            'name': 'ZAD Hoodie Black',
            'type': 'consu',
            'is_storable': True,
            'default_code': 'ZAD-HD-001',
            'barcode': '8901234567890',
        })
        cls.env['stock.quant']._update_available_quantity(
            cls.product, cls.wh_store_a.lot_stock_id, 20.0
        )

    def _qty_at(self, location):
        self.env.invalidate_all()
        return self.product.with_context(location=location.id).qty_available

    def test_01_two_step_transfer_full_receipt(self):
        transfer = self.env['inter.store.transfer'].create({
            'source_warehouse_id': self.wh_store_a.id,
            'dest_warehouse_id': self.wh_store_b.id,
            'transfer_mode': 'two_step',
            'line_ids': [(0, 0, {
                'product_id': self.product.id,
                'qty_requested': 6.0,
            })],
        })
        self.assertTrue(transfer.name.startswith('IST/'))
        self.assertEqual(transfer.state, 'draft')
        self.assertEqual(transfer.line_ids.available_qty, 20.0)

        transfer.action_dispatch()
        self.assertEqual(transfer.state, 'in_transit')
        self.assertEqual(transfer.picking_count, 1)
        self.assertEqual(transfer.dispatch_picking_id.state, 'done')
        self.assertEqual(transfer.dispatch_picking_id.inter_store_transfer_id, transfer)
        self.assertEqual(self._qty_at(self.wh_store_a.lot_stock_id), 14.0)
        self.assertEqual(self._qty_at(transfer.transit_location_id), 6.0)
        self.assertEqual(self._qty_at(self.wh_store_b.lot_stock_id), 0.0)

        transfer.action_receive()
        self.assertEqual(transfer.state, 'done')
        self.assertFalse(transfer.has_shortage)
        self.assertEqual(transfer.picking_count, 2)
        self.assertEqual(transfer.receipt_picking_id.state, 'done')
        self.assertEqual(self._qty_at(self.wh_store_a.lot_stock_id), 14.0)
        self.assertEqual(self._qty_at(transfer.transit_location_id), 0.0)
        self.assertEqual(self._qty_at(self.wh_store_b.lot_stock_id), 6.0)

        html, _ = self.env['ir.actions.report']._render_qweb_html(
            'inter_store_transfer.action_report_inter_store_transfer',
            transfer.ids,
        )
        self.assertIn(transfer.name.encode(), html)

    def test_02_one_step_direct_transfer(self):
        transfer = self.env['inter.store.transfer'].create({
            'source_warehouse_id': self.wh_store_a.id,
            'dest_warehouse_id': self.wh_store_b.id,
            'transfer_mode': 'one_step',
            'line_ids': [(0, 0, {
                'product_id': self.product.id,
                'qty_requested': 5.0,
            })],
        })
        transfer.action_dispatch()
        self.assertEqual(transfer.state, 'done')
        self.assertEqual(transfer.picking_count, 1)
        self.assertEqual(transfer.dispatch_picking_id.state, 'done')
        self.assertEqual(self._qty_at(self.wh_store_a.lot_stock_id), 15.0)
        self.assertEqual(self._qty_at(self.wh_store_b.lot_stock_id), 5.0)

    def test_03_two_step_with_shortage(self):
        transfer = self.env['inter.store.transfer'].create({
            'source_warehouse_id': self.wh_store_a.id,
            'dest_warehouse_id': self.wh_store_b.id,
            'transfer_mode': 'two_step',
            'line_ids': [(0, 0, {
                'product_id': self.product.id,
                'qty_requested': 10.0,
            })],
        })
        transfer.action_dispatch()
        transfer.line_ids.qty_received = 7.0
        transfer.action_receive()

        self.assertEqual(transfer.state, 'done')
        self.assertTrue(transfer.has_shortage)
        self.assertEqual(transfer.line_ids.qty_shortage, 3.0)
        self.assertEqual(self._qty_at(self.wh_store_a.lot_stock_id), 10.0)
        self.assertEqual(self._qty_at(self.wh_store_b.lot_stock_id), 7.0)
        self.assertEqual(self._qty_at(transfer.transit_location_id), 3.0)

    def test_04_cancel_in_transit_returns_stock(self):
        transfer = self.env['inter.store.transfer'].create({
            'source_warehouse_id': self.wh_store_a.id,
            'dest_warehouse_id': self.wh_store_b.id,
            'transfer_mode': 'two_step',
            'line_ids': [(0, 0, {
                'product_id': self.product.id,
                'qty_requested': 8.0,
            })],
        })
        transfer.action_dispatch()
        self.assertEqual(self._qty_at(self.wh_store_a.lot_stock_id), 12.0)
        self.assertEqual(self._qty_at(transfer.transit_location_id), 8.0)

        transfer.action_cancel()
        self.assertEqual(transfer.state, 'cancel')
        self.assertEqual(transfer.picking_count, 2)
        self.assertEqual(transfer.return_picking_id.state, 'done')
        self.assertEqual(self._qty_at(self.wh_store_a.lot_stock_id), 20.0)
        self.assertEqual(self._qty_at(transfer.transit_location_id), 0.0)

        with self.assertRaises(UserError):
            transfer.action_reset_draft()

    def test_05_barcode_scan_and_validations(self):
        with self.assertRaises(ValidationError):
            self.env['inter.store.transfer'].create({
                'source_warehouse_id': self.wh_store_a.id,
                'dest_warehouse_id': self.wh_store_a.id,
            })

        transfer = self.env['inter.store.transfer'].new({
            'source_warehouse_id': self.wh_store_a.id,
            'dest_warehouse_id': self.wh_store_b.id,
        })
        transfer.barcode_scan = '8901234567890'
        transfer._onchange_barcode_scan()
        self.assertEqual(len(transfer.line_ids), 1)
        self.assertEqual(transfer.line_ids.qty_requested, 1.0)

        transfer.barcode_scan = 'ZAD-HD-001'
        transfer._onchange_barcode_scan()
        self.assertEqual(len(transfer.line_ids), 1)
        self.assertEqual(transfer.line_ids.qty_requested, 2.0)

        saved = self.env['inter.store.transfer'].create({
            'source_warehouse_id': self.wh_store_a.id,
            'dest_warehouse_id': self.wh_store_b.id,
            'line_ids': [(0, 0, {
                'product_id': self.product.id,
                'qty_requested': 4.0,
            })],
        })
        saved.action_dispatch()

        with self.assertRaises(UserError):
            saved.line_ids.unlink()
        with self.assertRaises(UserError):
            saved.write({'line_ids': [(0, 0, {
                'product_id': self.product.id,
                'qty_requested': 1.0,
            })]})

        saved.line_ids.qty_received = 5.0
        with self.assertRaises(UserError):
            saved.action_receive()

        saved.line_ids.qty_received = -1.0
        with self.assertRaises(UserError):
            saved.action_receive()

    def test_06_default_source_shop_and_dest_online(self):
        wh_online = self.env['stock.warehouse'].create({
            'name': 'Online Store',
            'code': 'ONL',
            'company_id': self.company.id,
        })
        defaults = self.env['inter.store.transfer'].default_get([
            'source_warehouse_id', 'dest_warehouse_id',
        ])
        self.assertNotEqual(defaults['source_warehouse_id'], wh_online.id)
        self.assertEqual(defaults['dest_warehouse_id'], wh_online.id)

    def test_07_security_group_isolation(self):
        root_menu = self.env.ref('inter_store_transfer.menu_inter_store_transfer_root')
        grp_internal = self.env.ref('base.group_user')
        grp_stock = self.env.ref('stock.group_stock_user')
        grp_ist = self.env.ref('inter_store_transfer.group_inter_store_transfer')

        user_without = self.env['res.users'].create({
            'name': 'No Transfer Access User',
            'login': 'no_ist_user',
            'groups_id': [(6, 0, [grp_internal.id, grp_stock.id])],
        })
        user_with = self.env['res.users'].create({
            'name': 'Enrolled Transfer User',
            'login': 'enrolled_ist_user',
            'groups_id': [(6, 0, [grp_internal.id, grp_ist.id])],
        })

        # User NOT in group cannot see root app and cannot access records
        self.assertNotIn(root_menu.id, self.env['ir.ui.menu'].with_user(user_without)._visible_menu_ids())
        with self.assertRaises(AccessError):
            self.env['inter.store.transfer'].with_user(user_without).search([])

        # User enrolled ONLY in Inter-Store Transfer (no Inventory app) sees root app and completes full 2-step flow
        self.assertIn(root_menu.id, self.env['ir.ui.menu'].with_user(user_with)._visible_menu_ids())
        Transfer = self.env['inter.store.transfer'].with_user(user_with)
        t = Transfer.create({
            'source_warehouse_id': self.wh_store_a.id,
            'dest_warehouse_id': self.wh_store_b.id,
            'line_ids': [(0, 0, {
                'product_id': self.product.id,
                'qty_requested': 3.0,
            })],
        })
        self.assertEqual(t.line_ids.available_qty, 20.0)
        t.action_dispatch()
        self.assertEqual(t.state, 'in_transit')
        t.action_receive()
        self.assertEqual(t.state, 'done')
        self.assertEqual(self._qty_at(self.wh_store_a.lot_stock_id), 17.0)
        self.assertEqual(self._qty_at(self.wh_store_b.lot_stock_id), 3.0)

