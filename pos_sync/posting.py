"""Import one authenticated retail sale inside the receiver's transaction."""
from odoo import Command


class SessionUnavailable(Exception):
    pass


class InvalidSale(Exception):
    pass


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


def match_payment(methods, device, payment):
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
            matched.use_payment_terminal or (payment['amount'] < 0 and not matched.is_cash_count)):
        raise InvalidSale('Missing, ambiguous or unsupported payment method')
    return matched


def restore_stock_times(pickings, fallback, times=None, products=None):
    """Only adjust operational dates on completed POS transfers."""
    done = pickings.filtered(lambda p: p.state == 'done').sorted('id')
    if not times:
        moves = done.move_ids.filtered(lambda m: m.state == 'done')
        done.write({'date_done': fallback})
        moves.write({'date': fallback})
        moves.move_line_ids.write({'date': fallback})
        return
    if len(done) != len(times):
        raise InvalidSale('Completed transfers differ between registers')
    for pick, source in zip(done, times):
        pick.date_done = source['transfer']
        remaining = list(pick.move_ids.filtered(lambda m: m.state == 'done').sorted('id'))
        for item in source['moves']:
            product = products[item['product_line']]
            move = next((m for m in remaining if m.product_id == product), None)
            if not move or len(move.move_line_ids) != len(item['lines']):
                raise InvalidSale('Stock movement details differ between registers')
            remaining.remove(move)
            move.date = item['move']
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
        product = match_product(env, config.company_id, device, line)
        products.append(product)
        if line['unit'] < 0 or not 0 <= line['discount'] <= 100:
            raise InvalidSale('Invalid price or discount')
        taxes = product.taxes_id.filtered(lambda t: t.company_id == config.company_id)
        amounts = taxes.compute_all(line['unit'] * (1 - line['discount'] / 100),
                                    currency, line['qty'], product=product)
        gross, net = amounts['total_included'], amounts['total_excluded']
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
    for payment in sale['payments']:
        method = match_payment(session.payment_method_ids, device, payment)
        payments.append(Command.create(dict(
            payment_method_id=method.id, amount=payment['amount'],
            payment_date=payment.get('paid_utc', sale['sold_utc']), is_change=payment['amount'] < 0,
        )))
    paid = sum(p['amount'] for p in sale['payments'])
    returned = currency.round(-sum(p['amount'] for p in sale['payments'] if p['amount'] < 0))
    if currency.compare_amounts(returned, sale.get('amount_return', returned)):
        raise InvalidSale('Change does not match payment lines')
    if currency.compare_amounts(total, sale['total']) or currency.compare_amounts(total, paid):
        raise InvalidSale('Totals differ')
    orders = env['pos.order']
    order_id = orders._process_order(dict(
        name=sale.get('pos_reference') or f"{device['code']}/{sale['order']}", uuid=sale['order'],
        date_order=sale['sold_utc'], session_id=session.id, user_id=env.uid,
        company_id=config.company_id.id, pricelist_id=config.pricelist_id.id,
        lines=lines, payment_ids=payments, state='paid', to_invoice=False,
        amount_tax=currency.round(tax), amount_total=currency.round(total),
        # Odoo adds another negative payment for a nonzero amount_return here.
        amount_paid=paid, amount_return=0,
    ), False)
    order = orders.browse(order_id)
    if returned:
        order.amount_return = returned
    restore_stock_times(order.picking_ids, sale['sold_utc'], sale.get('stock_times'), products)
    if (order.state != 'paid' or order.session_id != session or
            currency.compare_amounts(order.amount_total, total) or
            currency.compare_amounts(order.amount_paid, total)):
        raise InvalidSale('Odoo could not finalize this sale')
    return order
