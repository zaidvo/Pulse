import base64

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare, float_is_zero


class InterStoreTransfer(models.Model):
    _name = 'inter.store.transfer'
    _description = 'Inter-Store Transfer'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date desc, id desc'

    name = fields.Char(
        string='Transfer Reference',
        required=True,
        copy=False,
        readonly=True,
        default=lambda self: _('New'),
        index=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('in_transit', 'In Transit'),
            ('done', 'Received'),
            ('cancel', 'Cancelled'),
        ],
        string='Status',
        default='draft',
        required=True,
        copy=False,
        tracking=True,
        index=True,
    )
    transfer_mode = fields.Selection(
        [
            ('two_step', 'Two-Step (Dispatch → Receive)'),
            ('one_step', 'Direct (Instant Transfer)'),
        ],
        string='Transfer Mode',
        default='two_step',
        required=True,
        tracking=True,
    )
    @api.model
    def _default_source_warehouse_id(self):
        warehouses = self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)],
            order='id asc',
        )
        if not warehouses:
            return False
        non_online = warehouses.filtered(lambda w: 'online' not in (w.name or '').lower() and w.code != 'ONL')
        return (non_online[:1] or warehouses[:1]).id

    @api.model
    def _default_dest_warehouse_id(self):
        warehouses = self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)],
            order='id asc',
        )
        if len(warehouses) < 2:
            return False
        source_id = self._default_source_warehouse_id()
        others = warehouses.filtered(lambda w: w.id != source_id)
        online = others.filtered(lambda w: 'online' in (w.name or '').lower() or w.code == 'ONL')
        return (online[:1] or others[:1]).id

    source_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='From Store',
        required=True,
        default=_default_source_warehouse_id,
        domain="[('company_id', '=', company_id)]",
        tracking=True,
    )
    dest_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='To Store',
        required=True,
        default=_default_dest_warehouse_id,
        domain="[('company_id', '=', company_id)]",
        tracking=True,
    )
    source_location_id = fields.Many2one(
        'stock.location',
        string='Source Location',
        compute='_compute_locations',
        store=True,
        precompute=True,
        readonly=False,
        required=True,
        domain="[('usage', '=', 'internal'), '|', ('company_id', '=', False), ('company_id', '=', company_id)]",
    )
    dest_location_id = fields.Many2one(
        'stock.location',
        string='Destination Location',
        compute='_compute_locations',
        store=True,
        precompute=True,
        readonly=False,
        required=True,
        domain="[('usage', '=', 'internal'), '|', ('company_id', '=', False), ('company_id', '=', company_id)]",
    )
    transit_location_id = fields.Many2one(
        'stock.location',
        string='Transit Location',
        readonly=True,
        copy=False,
    )
    date = fields.Datetime(
        string='Transfer Date',
        required=True,
        default=fields.Datetime.now,
        tracking=True,
    )
    requested_by_id = fields.Many2one(
        'res.users',
        string='Requested By',
        default=lambda self: self.env.user,
        tracking=True,
    )
    dispatched_by_id = fields.Many2one(
        'res.users',
        string='Dispatched By',
        readonly=True,
        copy=False,
        tracking=True,
    )
    dispatched_date = fields.Datetime(
        string='Dispatched On',
        readonly=True,
        copy=False,
    )
    received_by_id = fields.Many2one(
        'res.users',
        string='Received By',
        readonly=True,
        copy=False,
        tracking=True,
    )
    received_date = fields.Datetime(
        string='Received On',
        readonly=True,
        copy=False,
    )
    barcode_scan = fields.Char(
        string='Scan Barcode / SKU',
        store=False,
        help='Scan a product barcode or type its internal reference to add or increment a line.',
    )
    note = fields.Text(string='Notes / Courier / Gate Pass Info')

    line_ids = fields.One2many(
        'inter.store.transfer.line',
        'transfer_id',
        string='Products',
        copy=True,
    )
    picking_ids = fields.One2many(
        'stock.picking',
        'inter_store_transfer_id',
        string='Stock Transfers',
        readonly=True,
        copy=False,
    )
    dispatch_picking_id = fields.Many2one(
        'stock.picking',
        string='Dispatch Transfer',
        readonly=True,
        copy=False,
    )
    receipt_picking_id = fields.Many2one(
        'stock.picking',
        string='Receipt Transfer',
        readonly=True,
        copy=False,
    )
    return_picking_id = fields.Many2one(
        'stock.picking',
        string='Return Transfer',
        readonly=True,
        copy=False,
    )
    picking_count = fields.Integer(
        string='Transfers',
        compute='_compute_picking_count',
    )
    total_qty_requested = fields.Float(
        string='Total Requested',
        compute='_compute_totals',
        digits='Product Unit of Measure',
    )
    total_qty_dispatched = fields.Float(
        string='Total Dispatched',
        compute='_compute_totals',
        digits='Product Unit of Measure',
    )
    total_qty_received = fields.Float(
        string='Total Received',
        compute='_compute_totals',
        digits='Product Unit of Measure',
    )
    has_shortage = fields.Boolean(
        string='Has Shortage',
        compute='_compute_has_shortage',
        store=True,
    )

    @api.depends('source_warehouse_id', 'dest_warehouse_id')
    def _compute_locations(self):
        for rec in self:
            if rec.source_warehouse_id:
                rec.source_location_id = rec.source_warehouse_id.lot_stock_id
            if rec.dest_warehouse_id:
                rec.dest_location_id = rec.dest_warehouse_id.lot_stock_id

    @api.depends('picking_ids')
    def _compute_picking_count(self):
        for rec in self:
            rec.picking_count = len(rec.picking_ids)

    @api.depends('line_ids.qty_requested', 'line_ids.qty_dispatched', 'line_ids.qty_received')
    def _compute_totals(self):
        for rec in self:
            rec.total_qty_requested = sum(rec.line_ids.mapped('qty_requested'))
            rec.total_qty_dispatched = sum(rec.line_ids.mapped('qty_dispatched'))
            rec.total_qty_received = sum(rec.line_ids.mapped('qty_received'))

    @api.depends('line_ids.qty_dispatched', 'line_ids.qty_received', 'line_ids.product_uom_id', 'state')
    def _compute_has_shortage(self):
        for rec in self:
            rec.has_shortage = rec.state == 'done' and any(
                float_compare(
                    line.qty_dispatched,
                    line.qty_received,
                    precision_rounding=line.product_uom_id.rounding or 0.01,
                ) > 0
                for line in rec.line_ids
            )

    @api.constrains('source_location_id', 'dest_location_id')
    def _check_different_locations(self):
        for rec in self:
            if rec.source_location_id and rec.dest_location_id and rec.source_location_id == rec.dest_location_id:
                raise ValidationError(_('Source and destination locations must be different.'))

    @api.onchange('barcode_scan')
    def _onchange_barcode_scan(self):
        code = (self.barcode_scan or '').strip()
        if not code:
            return
        self.barcode_scan = False
        if self.state != 'draft':
            return {
                'warning': {
                    'title': _('Transfer Locked'),
                    'message': _('Products can only be scanned while the transfer is in Draft.'),
                }
            }
        product = self.env['product.product'].search([
            ('type', '!=', 'service'),
            '|', ('barcode', '=', code), ('default_code', '=', code),
        ], limit=1)
        if not product:
            return {
                'warning': {
                    'title': _('Product Not Found'),
                    'message': _('No physical product matched barcode or SKU "%s".', code),
                }
            }
        existing = self.line_ids.filtered(lambda l: l.product_id == product)[:1]
        if existing:
            existing.qty_requested += 1.0
        else:
            self.line_ids = [(0, 0, {
                'product_id': product.id,
                'product_uom_id': product.uom_id.id,
                'qty_requested': 1.0,
            })]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                company_id = vals.get('company_id') or self.env.company.id
                vals['name'] = (
                    self.env['ir.sequence']
                    .with_company(company_id)
                    .next_by_code('inter.store.transfer')
                    or _('New')
                )
        return super().create(vals_list)

    def unlink(self):
        for rec in self:
            if rec.state not in ('draft', 'cancel') or rec.picking_ids:
                raise UserError(_(
                    'You can only delete draft or cancelled transfers that have no stock transfers.'
                ))
        return super().unlink()

    def _get_or_create_transit_location(self):
        self.ensure_one()
        Location = self.env['stock.location'].sudo()
        transit = Location.search([
            ('usage', '=', 'transit'),
            ('name', '=', 'Inter-Store Transit'),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not transit:
            virtual_parent = self.env.ref(
                'stock.stock_location_locations_virtual',
                raise_if_not_found=False,
            )
            transit = Location.create({
                'name': 'Inter-Store Transit',
                'usage': 'transit',
                'location_id': virtual_parent.id if virtual_parent else False,
                'company_id': self.company_id.id,
            })
        return transit

    def _check_transfer_access(self):
        if not (self.env.su or self.env.user.has_group('inter_store_transfer.group_inter_store_transfer')):
            raise AccessError(_('You must be enrolled in the Inter-Store Transfer group to perform this action.'))
        if not self.env.su:
            self.check_access('write')

    def _get_internal_picking_type(self, warehouse):
        self.ensure_one()
        wh = warehouse.sudo()
        picking_type = wh.int_type_id
        if not picking_type:
            picking_type = self.env['stock.picking.type'].sudo().search([
                ('code', '=', 'internal'),
                ('warehouse_id', '=', wh.id),
                ('company_id', '=', self.company_id.id),
            ], limit=1)
        if not picking_type:
            picking_type = self.env['stock.picking.type'].sudo().search([
                ('code', '=', 'internal'),
                ('company_id', '=', self.company_id.id),
            ], limit=1)
        if not picking_type:
            raise UserError(_(
                'No Internal Transfer operation type found for store "%s". '
                'Please check the warehouse configuration.',
                wh.display_name,
            ))
        return picking_type

    def _create_and_validate_picking(self, picking_type, src_loc, dst_loc, line_qty_pairs, origin_suffix=''):
        """Create a native Odoo stock.picking with stock.moves and validate it immediately."""
        self.ensure_one()
        self._check_transfer_access()
        company = self.company_id
        origin = f'{self.name} ({origin_suffix})' if origin_suffix else self.name
        Picking = self.env['stock.picking'].sudo().with_company(company)
        Move = self.env['stock.move'].sudo().with_company(company)
        picking = Picking.create({
            'picking_type_id': picking_type.id,
            'location_id': src_loc.id,
            'location_dest_id': dst_loc.id,
            'origin': origin,
            'company_id': company.id,
            'inter_store_transfer_id': self.id,
            'scheduled_date': fields.Datetime.now(),
        })
        move_vals = []
        for line, qty in line_qty_pairs:
            if float_is_zero(qty, precision_rounding=line.product_uom_id.rounding or 0.01):
                continue
            move_vals.append({
                'name': line.product_id.display_name,
                'product_id': line.product_id.id,
                'product_uom_qty': qty,
                'product_uom': line.product_uom_id.id,
                'picking_id': picking.id,
                'picking_type_id': picking_type.id,
                'location_id': src_loc.id,
                'location_dest_id': dst_loc.id,
                'company_id': company.id,
                'origin': origin,
            })
        if not move_vals:
            picking.unlink()
            return self.env['stock.picking']

        Move.create(move_vals)
        picking.action_confirm()
        picking.action_assign()
        for move in picking.move_ids:
            if float_is_zero(move.quantity, precision_rounding=move.product_uom.rounding):
                move.quantity = move.product_uom_qty
            move.picked = True
        picking.with_context(
            skip_backorder=True,
            picking_ids_not_to_backorder=picking.ids,
            skip_sms=True,
        ).button_validate()
        if picking.state != 'done':
            raise UserError(_(
                'Stock transfer %s could not be validated automatically (current status: %s). '
                'If any product is tracked by Lot/Serial Number, ensure sufficient tracked stock is available at %s.',
                picking.name,
                picking.state,
                src_loc.display_name,
            ))
        return picking

    def _validate_draft_before_dispatch(self):
        self.ensure_one()
        if self.state != 'draft':
            raise UserError(_('Only Draft transfers can be dispatched.'))
        if self.source_location_id == self.dest_location_id:
            raise UserError(_('Source and destination locations must be different.'))
        if not self.line_ids:
            raise UserError(_('Please add at least one product line before transferring.'))
        for line in self.line_ids:
            if float_compare(line.qty_requested, 0.0, precision_rounding=line.product_uom_id.rounding or 0.01) <= 0:
                raise UserError(_(
                    'Requested quantity for "%s" must be greater than zero.',
                    line.product_id.display_name,
                ))

    def action_dispatch(self):
        for rec in self:
            rec._validate_draft_before_dispatch()
            picking_type = rec._get_internal_picking_type(rec.source_warehouse_id)
            pairs = [(line, line.qty_requested) for line in rec.line_ids]
            now = fields.Datetime.now()

            if rec.transfer_mode == 'one_step':
                picking = rec._create_and_validate_picking(
                    picking_type=picking_type,
                    src_loc=rec.source_location_id,
                    dst_loc=rec.dest_location_id,
                    line_qty_pairs=pairs,
                    origin_suffix=_('Direct'),
                )
                for line in rec.line_ids:
                    line.write({
                        'qty_dispatched': line.qty_requested,
                        'qty_received': line.qty_requested,
                    })
                rec.write({
                    'state': 'done',
                    'dispatch_picking_id': picking.id,
                    'dispatched_by_id': self.env.user.id,
                    'dispatched_date': now,
                    'received_by_id': self.env.user.id,
                    'received_date': now,
                })
                rec._message_log(body=_(
                    'Direct transfer completed (%s → %s). Stock Transfer: %s.',
                    rec.source_warehouse_id.display_name,
                    rec.dest_warehouse_id.display_name,
                    picking.name,
                ))
            else:
                transit = rec._get_or_create_transit_location()
                picking = rec._create_and_validate_picking(
                    picking_type=picking_type,
                    src_loc=rec.source_location_id,
                    dst_loc=transit,
                    line_qty_pairs=pairs,
                    origin_suffix=_('Dispatch'),
                )
                for line in rec.line_ids:
                    line.write({
                        'qty_dispatched': line.qty_requested,
                        'qty_received': line.qty_requested,
                    })
                rec.write({
                    'state': 'in_transit',
                    'transit_location_id': transit.id,
                    'dispatch_picking_id': picking.id,
                    'dispatched_by_id': self.env.user.id,
                    'dispatched_date': now,
                })
                rec._message_log(body=_(
                    'Goods dispatched from %s to In Transit. Stock Transfer: %s.',
                    rec.source_warehouse_id.display_name,
                    picking.name,
                ))
        return True

    def action_receive(self):
        for rec in self:
            if rec.state != 'in_transit':
                raise UserError(_('Only In Transit transfers can be received.'))
            transit = rec.transit_location_id or rec._get_or_create_transit_location()
            shortages = []
            pairs = []
            for line in rec.line_ids:
                rounding = line.product_uom_id.rounding or 0.01
                if float_compare(line.qty_received, 0.0, precision_rounding=rounding) < 0:
                    raise UserError(_(
                        'Received quantity for "%s" cannot be negative.',
                        line.product_id.display_name,
                    ))
                if float_compare(line.qty_received, line.qty_dispatched, precision_rounding=rounding) > 0:
                    raise UserError(_(
                        'Received quantity for "%s" (%.2f) cannot exceed dispatched quantity (%.2f).',
                        line.product_id.display_name,
                        line.qty_received,
                        line.qty_dispatched,
                    ))
                pairs.append((line, line.qty_received))
                diff = line.qty_dispatched - line.qty_received
                if float_compare(diff, 0.0, precision_rounding=rounding) > 0:
                    shortages.append(f'{line.product_id.display_name}: -{diff:g} {line.product_uom_id.name}')

            picking_type = rec._get_internal_picking_type(rec.dest_warehouse_id)
            receipt_picking = rec._create_and_validate_picking(
                picking_type=picking_type,
                src_loc=transit,
                dst_loc=rec.dest_location_id,
                line_qty_pairs=pairs,
                origin_suffix=_('Receipt'),
            )
            rec.write({
                'state': 'done',
                'receipt_picking_id': receipt_picking.id if receipt_picking else False,
                'received_by_id': self.env.user.id,
                'received_date': fields.Datetime.now(),
            })
            if shortages:
                rec._message_log(body=_(
                    'Goods received at %s with shortages (remaining qty stays in %s for audit): %s. '
                    'Receipt Transfer: %s.',
                    rec.dest_warehouse_id.display_name,
                    transit.display_name,
                    ', '.join(shortages),
                    receipt_picking.name if receipt_picking else _('None (0 received)'),
                ))
            else:
                rec._message_log(body=_(
                    'Goods received in full at %s. Stock Transfer: %s.',
                    rec.dest_warehouse_id.display_name,
                    receipt_picking.name,
                ))
        return True

    def action_cancel(self):
        for rec in self:
            if rec.state == 'done':
                raise UserError(_('A received transfer cannot be cancelled. Create a new transfer back instead.'))
            if rec.state == 'cancel':
                continue
            if rec.state == 'in_transit':
                transit = rec.transit_location_id or rec._get_or_create_transit_location()
                picking_type = rec._get_internal_picking_type(rec.source_warehouse_id)
                pairs = [(line, line.qty_dispatched) for line in rec.line_ids]
                return_picking = rec._create_and_validate_picking(
                    picking_type=picking_type,
                    src_loc=transit,
                    dst_loc=rec.source_location_id,
                    line_qty_pairs=pairs,
                    origin_suffix=_('Return'),
                )
                for line in rec.line_ids:
                    line.qty_received = 0.0
                rec.write({
                    'state': 'cancel',
                    'return_picking_id': return_picking.id if return_picking else False,
                })
                rec._message_log(body=_(
                    'In-transit transfer cancelled and stock returned to %s. Return Transfer: %s.',
                    rec.source_warehouse_id.display_name,
                    return_picking.name if return_picking else '-',
                ))
            else:
                rec.write({'state': 'cancel'})
        return True

    def action_reset_draft(self):
        for rec in self:
            if rec.state != 'cancel':
                raise UserError(_('Only cancelled transfers can be reset to Draft.'))
            if rec.picking_ids:
                raise UserError(_(
                    'This transfer already has completed stock moves. Please Duplicate it instead of resetting to Draft.'
                ))
            rec.write({'state': 'draft'})
        return True

    def action_view_pickings(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('stock.action_picking_tree_all')
        pickings = self.picking_ids
        if len(pickings) == 1:
            action['views'] = [(self.env.ref('stock.view_picking_form').id, 'form')]
            action['res_id'] = pickings.id
        else:
            action['domain'] = [('id', 'in', pickings.ids)]
        return action

    def action_print_transfer_slip(self):
        self.ensure_one()
        return self.env.ref(
            'inter_store_transfer.action_report_inter_store_transfer'
        ).report_action(self)

    def _get_barcode_data_uri(self):
        self.ensure_one()
        if not self.name:
            return ''
        png = self.env['ir.actions.report'].barcode(
            'Code128', self.name, width=260, height=46, humanreadable=0
        )
        return 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')


class InterStoreTransferLine(models.Model):
    _name = 'inter.store.transfer.line'
    _description = 'Inter-Store Transfer Line'
    _order = 'id'

    transfer_id = fields.Many2one(
        'inter.store.transfer',
        string='Transfer',
        required=True,
        ondelete='cascade',
        index=True,
    )
    company_id = fields.Many2one(
        related='transfer_id.company_id',
        store=True,
        readonly=True,
    )
    state = fields.Selection(
        related='transfer_id.state',
        readonly=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        required=True,
        domain="[('type', '!=', 'service')]",
    )
    product_uom_id = fields.Many2one(
        'uom.uom',
        string='Unit',
        compute='_compute_product_uom',
        store=True,
        precompute=True,
        readonly=False,
        required=True,
    )
    available_qty = fields.Float(
        string='On Hand (From Store)',
        compute='_compute_available_qty',
        digits='Product Unit of Measure',
    )
    qty_requested = fields.Float(
        string='Qty',
        required=True,
        default=1.0,
        digits='Product Unit of Measure',
    )
    qty_dispatched = fields.Float(
        string='Dispatched',
        readonly=True,
        default=0.0,
        digits='Product Unit of Measure',
    )
    qty_received = fields.Float(
        string='Received',
        default=0.0,
        digits='Product Unit of Measure',
    )
    qty_shortage = fields.Float(
        string='Shortage',
        compute='_compute_qty_shortage',
        digits='Product Unit of Measure',
    )
    note = fields.Char(string='Remark')

    @api.depends('product_id')
    def _compute_product_uom(self):
        for line in self:
            if line.product_id and not line.product_uom_id:
                line.product_uom_id = line.product_id.uom_id
            elif line.product_id and line.product_uom_id.category_id != line.product_id.uom_id.category_id:
                line.product_uom_id = line.product_id.uom_id

    @api.depends('product_id', 'transfer_id.source_location_id')
    def _compute_available_qty(self):
        for line in self:
            loc = line.transfer_id.source_location_id
            if line.product_id and loc:
                line.available_qty = line.product_id.sudo().with_context(location=loc.id).qty_available
            else:
                line.available_qty = 0.0

    @api.depends('qty_dispatched', 'qty_received')
    def _compute_qty_shortage(self):
        for line in self:
            line.qty_shortage = max(0.0, line.qty_dispatched - line.qty_received)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            transfer_id = vals.get('transfer_id')
            if transfer_id:
                transfer = self.env['inter.store.transfer'].browse(transfer_id)
                if transfer.state != 'draft':
                    raise UserError(_('You can only add product lines while the transfer is in Draft.'))
        return super().create(vals_list)

    def unlink(self):
        for line in self:
            if line.transfer_id.state != 'draft':
                raise UserError(_('You can only remove product lines while the transfer is in Draft.'))
        return super().unlink()
