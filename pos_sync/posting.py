"""Import one authenticated retail sale inside the receiver's transaction."""
from odoo import Command, models
from .protocol import contact_values


_RESTORE_SCHEDULE = object()


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def _set_scheduled_date(self):
        # The native inverse reschedules moves and rejects completed transfers.
        # Only the internal replay below can supply this Python object.
        if self.env.context.get('_sync_schedule') is _RESTORE_SCHEDULE:
            return
        return super()._set_scheduled_date()


class SessionUnavailable(Exception):
    pass


class InvalidSale(Exception):
    pass


def rounding_rule(config):
    rule = config.rounding_method
    return dict(step=rule.rounding, method=rule.rounding_method,
                cash_only=config.only_round_cash_method)


def tax_snapshot(tax):
    return dict(sync_uuid=tax.sync_uuid, rate=tax.amount, amount_type=tax.amount_type,
                price_include=tax.price_include, sequence=tax.sequence,
                include_base_amount=tax.include_base_amount, is_base_affected=tax.is_base_affected)


def original_taxes(env, company, specs):
    # An empty list explicitly means the checkout was untaxed.
    Tax = env['account.tax'].with_company(company).with_context(active_test=False)
    if not specs:
        return Tax
    taxes = Tax.search([('company_id', '=', company.id), ('type_tax_use', '=', 'sale'),
                        ('sync_uuid', 'in', [s['sync_uuid'] for s in specs])])
    by_key = {tax.sync_uuid: tax for tax in taxes}
    for spec in specs:
        key = spec['sync_uuid']
        tax = by_key.get(key)
        if not tax:
            raise InvalidSale('Original sales tax missing for this company: %s' % key)
        if tax_snapshot(tax) != spec:
            raise InvalidSale('Original sales tax calculation changed: %s' % key)
    return taxes


def attributes(values):
    return sorted([[v.attribute_id.name, v.name] for v in values.with_context(lang='en_US')])


def match_product(env, company, device, line):
    domain = [('company_id', 'in', [False, company.id]),
              ('available_in_pos', '=', True), ('sale_ok', '=', True)]
    products = env['product.product'].with_context(active_test=True)
    sku, barcode = line['key'], line.get('barcode')
    product = products.search(domain + [('default_code', '=', sku)], limit=2) if sku else products
    if len(product) > 1:
        raise InvalidSale('Ambiguous internal reference')
    if barcode:
        by_barcode = products.search(domain + [('barcode', '=', barcode)], limit=2)
        if product and ((by_barcode and by_barcode != product) or
                        (product.barcode and product.barcode != barcode)):
            raise InvalidSale('Internal reference and barcode disagree')
        product = product or by_barcode
    if not sku and not barcode and line.get('name'):
        candidates = products.search(domain + [('product_tmpl_id.name', '=', line['name'])])
        product = candidates.filtered(
            lambda p: attributes(p.product_template_attribute_value_ids) == line['variant'])
    if len(product) != 1 or product.tracking != 'none' or product.type == 'combo':
        raise InvalidSale('Missing, ambiguous or unsupported product')
    if 'skus' in device and product.default_code not in device['skus']:
        raise InvalidSale('Product outside authorized catalogue')
    return product


def match_discount(config, line):
    """An order-wide discount always posts to this register's own discount product."""
    product = (config.discount_product_id if 'discount_product_id' in config._fields
               else config.env['product.product'])
    if not config.module_pos_discount or not product:
        raise InvalidSale('Global discount is not enabled on the central register')
    if not line['key'] or product.default_code != line['key'] or line.get('options'):
        raise InvalidSale('Global discount product reference differs')
    return product


def match_options(product, line):
    available = product.product_tmpl_id.attribute_line_ids.product_template_value_ids
    selected = []
    for pair in line.get('options', []):
        value = available.filtered(lambda v: v.ptav_active and [v.attribute_id.name, v.name] == pair)
        if len(value) != 1 or value.id in selected or (
                value.attribute_id.create_variant != 'no_variant' and
                value not in product.product_template_attribute_value_ids):
            raise InvalidSale('Missing or ambiguous product option')
        selected.append(value.id)
    return selected


def match_payment(methods, device, payment, *, allow_payout=False):
    key, kind = payment['key'], payment.get('kind')
    aliases = device.get('payments', {})
    name = aliases.get(key, key)
    def normalize(value):
        return ' '.join(value.casefold().split())
    matched = methods.filtered(lambda m: m.name == name)
    if not matched:
        matched = methods.filtered(lambda m: normalize(m.name) == normalize(name))
    if not matched and kind and key not in aliases:
        matched = methods.filtered(lambda m: m.type == kind and not m.split_transactions
                                   and not m.use_payment_terminal)
    if (len(matched) != 1 or matched.type not in ('cash', 'bank') or
            (kind and matched.type != kind) or matched.split_transactions or
            matched.use_payment_terminal or (payment['amount'] < 0 and not allow_payout and not matched.is_cash_count)):
        raise InvalidSale('Missing, ambiguous or unsupported payment method')
    return matched


def restore_stock_times(pickings, fallback, times=None, products=None):
    """Only adjust operational dates on completed POS transfers."""
    done = pickings.filtered(lambda p: p.state == 'done').sorted('id')
    if not times:
        moves = done.move_ids.filtered(lambda m: m.state == 'done')
        done.with_context(_sync_schedule=_RESTORE_SCHEDULE).write(
            {'date_done': fallback, 'scheduled_date': fallback})
        moves.write({'date': fallback})
        moves.move_line_ids.write({'date': fallback})
        return
    if len(done) != len(times):
        raise InvalidSale('Completed transfers differ between registers')
    for pick, source in zip(done, times):
        pick.with_context(_sync_schedule=_RESTORE_SCHEDULE).write({
            'date_done': source['transfer'], 'scheduled_date': source.get('scheduled', fallback)})
        remaining = list(pick.move_ids.filtered(lambda m: m.state == 'done').sorted('id'))
        for item in source['moves']:
            product = products[item['product_line']]
            move = next((m for m in remaining if m.product_id == product), None)
            if not move:
                raise InvalidSale('Stock movement details differ between registers')
            remaining.remove(move)
            move.date = item['move']
            # Odoo allocates stock independently on each register. When it
            # splits or merges allocations, individual times no longer map.
            if len(move.move_line_ids) != len(item['lines']):
                move.move_line_ids.write({'date': item['move']})
                continue
            for line, date in zip(move.move_line_ids.sorted('id'), item['lines']):
                line.date = date
        if remaining:
            raise InvalidSale('Unexpected additional stock movements')


def post_sale(env, device, sale):
    config = env['pos.config'].browse(device['config']).exists()
    if not config or config.company_id.id != device['company'] or not config.active:
        raise SessionUnavailable()
    config = config.with_company(config.company_id)
    env = config.env
    session = config.current_session_id
    if not session:
        raise SessionUnavailable()
    # Serialize with session close and bind one local shift to one central shift.
    env.cr.execute("SELECT state FROM pos_session WHERE id = %s FOR UPDATE", [session.id])
    if env.cr.fetchone() != ('opened',):
        raise SessionUnavailable()
    if session.sync_source_shift and session.sync_source_shift != sale['shift']:
        raise SessionUnavailable()
    if not session.sync_source_shift:
        if env['pos.session'].search_count([('sync_source_shift', '=', sale['shift'])]):
            raise InvalidSale('Original central shift is closed')
        session.sync_source_shift = sale['shift']

    currency = config.currency_id
    if currency.name != sale['currency'] or config.default_fiscal_position_id:
        raise InvalidSale('Currency or fiscal position mismatch')
    if env['pos.order'].search_count([('uuid', '=', sale['order'])]):
        raise InvalidSale('Order UUID already exists outside this receipt')

    lines = []
    products = []
    total = tax = 0.0
    for line in sale['lines']:
        order_discount = line.get('global_discount') is True
        if order_discount:
            product = match_discount(config, line)
        else:
            product = match_product(env, config.company_id, device, line)
        products.append(product)
        if (line['unit'] < 0 and not order_discount) or not 0 <= line['discount'] <= 100:
            raise InvalidSale('Invalid price or discount')
        if sale['v'] >= 5:
            taxes = original_taxes(env, config.company_id, line['taxes'])
        else:
            # Existing queued sales predate tax snapshots.
            taxes = product.taxes_id.filtered(lambda t: t.company_id == config.company_id)
        amounts = taxes.compute_all(line['unit'] * (1 - line['discount'] / 100),
                                    currency, line['qty'], product=product)
        gross, net = amounts['total_included'], amounts['total_excluded']
        if sale['v'] >= 5 and (currency.compare_amounts(net, line['subtotal']) or
                               currency.compare_amounts(gross - net, line['tax_amount'])):
            raise InvalidSale('Original sale subtotal or tax amount differs')
        if currency.compare_amounts(gross, line['amount']):
            raise InvalidSale('Line totals or taxes differ')
        total += gross
        tax += gross - net
        lines.append(Command.create(dict(
            product_id=product.id,
            full_product_name=product.display_name + (
                ' (' + ', '.join(v for _, v in line['options']) + ')' if line.get('options') else ''),
            attribute_value_ids=[Command.set(match_options(product, line))],
            qty=line['qty'], price_unit=line['unit'], discount=line['discount'],
            tax_ids=[Command.set(taxes.ids)], price_subtotal=net,
            price_subtotal_incl=gross,
        )))

    payments = []
    tenders = []
    refund = sale['total'] < 0
    for payment in sale['payments']:
        method = match_payment(session.payment_method_ids, device, payment, allow_payout=refund)
        if payment['amount'] and (payment['amount'] < 0) == refund:
            tenders.append((method.is_cash_count, payment['amount']))
        payments.append(Command.create(dict(
            payment_method_id=method.id, amount=payment['amount'],
            payment_date=payment.get('paid_utc', sale['sold_utc']),
            is_change=not refund and payment['amount'] < 0,
        )))
    paid = sum(p['amount'] for p in sale['payments'])
    returned = 0 if refund else currency.round(-sum(p['amount'] for p in sale['payments'] if p['amount'] < 0))
    if currency.compare_amounts(returned, sale.get('amount_return', returned)):
        raise InvalidSale('Change does not match payment lines')
    adjustment = 0
    if sale['v'] == 6:
        if not config.cash_rounding or rounding_rule(config) != sale['rounding_rule']:
            raise InvalidSale('Cash rounding configuration differs')
        # Only the remaining balance on the last tender is rounded. Change
        # is already included in paid and must not be rounded a second time.
        if tenders and (tenders[-1][0] or not config.only_round_cash_method):
            remaining = total - sum(amount for _, amount in tenders[:-1])
            adjustment = config.rounding_method.compute_difference(currency, remaining)
        if currency.compare_amounts(adjustment, sale['rounding']):
            raise InvalidSale('Cash rounding adjustment differs')
    if (currency.compare_amounts(total + adjustment, paid) or
            (currency.compare_amounts(total, sale['total']) and
             (config.only_round_cash_method or currency.compare_amounts(paid, sale['total'])))):
        raise InvalidSale('Totals differ')
    orders = env['pos.order']
    order_id = orders._process_order(dict(
        name=sale.get('pos_reference') or f"{device['code']}/{sale['order']}", uuid=sale['order'],
        date_order=sale['sold_utc'], session_id=session.id, user_id=env.uid,
        company_id=config.company_id.id, pricelist_id=config.pricelist_id.id,
        lines=lines, payment_ids=payments, state='paid', to_invoice=False,
        amount_tax=currency.round(tax), amount_total=currency.round(sale['total']),
        # Odoo adds another negative payment for a nonzero amount_return here.
        amount_paid=paid, amount_return=0,
    ), False)
    order = orders.browse(order_id)
    contact = contact_values(sale, order._fields)
    if contact:
        order.write(contact)
    if returned:
        order.amount_return = returned
    restore_stock_times(order.picking_ids, sale['sold_utc'], sale.get('stock_times'), products)
    if (order.state != 'paid' or order.session_id != session or
            currency.compare_amounts(order.amount_total, sale['total']) or
            currency.compare_amounts(order.amount_paid, paid)):
        raise InvalidSale('Odoo could not finalize this sale')
    return order
