"""Transport-independent validation for a restricted pilot."""
import json
import re
from datetime import datetime
from uuid import UUID
from decimal import Decimal


# Customer Info on an order and the most characters each may keep.
CONTACT_FIELDS = {'contact_name': 20, 'contact_phone': 11}


def contact_values(values, fields):
    """Customer Info worth storing: trimmed non-empty text, cut to its limit.

    values is a payload or an order, fields the names the target model has.
    """
    result = {}
    for key, limit in CONTACT_FIELDS.items():
        value = values[key] if key in fields and key in values else None
        if isinstance(value, str) and value.strip():
            result[key] = value.strip()[:limit]
    return result


def encode(obj):
    return json.dumps(obj, allow_nan=False, sort_keys=True, separators=(',', ':'))


def shift_time(value):
    fmt = '%Y-%m-%d %H:%M:%S'
    if not isinstance(value, str) or len(value) != 19:
        raise ValueError('Expected a UTC session timestamp')
    parsed = datetime.strptime(value, fmt)
    if parsed.strftime(fmt) != value:
        raise ValueError('Invalid session timestamp')
    return parsed


def validate_opening(obj):
    keys = {'v', 'event', 'shift', 'currency', 'cash', 'notes', 'cash_control'}
    if isinstance(obj, dict) and 'opened_at' in obj:
        keys.add('opened_at')
        shift_time(obj['opened_at'])
    if not isinstance(obj, dict) or set(obj) != keys:
        raise ValueError('Unexpected opening payload')
    shift = obj['shift']
    if (obj['v'] != 1 or not isinstance(shift, str) or str(UUID(shift)) != shift
            or obj['event'] != shift or not isinstance(obj['currency'], str)
            or not re.fullmatch('[A-Z]{3}', obj['currency'])
            or type(obj['cash_control']) is not bool
            # Odoo opens with the last count, which may be negative.
            or type(obj['cash']) not in (float, int) or not -10**10 <= obj['cash'] <= 10**10
            or (not obj['cash_control'] and obj['cash'] != 0)
            or not isinstance(obj['notes'], str) or '\x00' in obj['notes']):
        raise ValueError('Invalid opening details')
    data = encode(obj)
    if len(data) > 262144:
        raise ValueError('Opening notes too long')
    return data


def validate_stock_times(times, line_count):
    if not isinstance(times, list):
        raise ValueError('Invalid stock transfers')
    for pick in times:
        if (not isinstance(pick, dict) or set(pick) not in ({'transfer', 'moves'}, {'transfer', 'moves', 'scheduled'})
                or not isinstance(pick['moves'], list)):
            raise ValueError('Invalid stock transfer')
        shift_time(pick['transfer'])
        if 'scheduled' in pick:
            shift_time(pick['scheduled'])
        for move in pick['moves']:
            if (not isinstance(move, dict) or set(move) != {'product_line', 'move', 'lines'}
                    or type(move['product_line']) is not int or not 0 <= move['product_line'] < line_count
                    or not isinstance(move['lines'], list)):
                raise ValueError('Invalid stock move')
            shift_time(move['move'])
            for date in move['lines']:
                shift_time(date)


def validate_salesperson(person):
    """Optional salesperson of a sale. Employee IDs are database-local."""
    if (not isinstance(person, dict) or set(person) != {'sync_uuid', 'name'}
            or not isinstance(person['sync_uuid'], str)
            or str(UUID(person['sync_uuid'])) != person['sync_uuid']
            or not isinstance(person['name'], str) or len(person['name']) > 256):
        raise ValueError('Invalid salesperson')


def validate(obj):
    expected = {'v','event','order','shift','sold_utc','currency','lines','payments','total','rounding'}
    if isinstance(obj, dict) and obj.get('v') == 6:
        expected.add('rounding_rule')
    if isinstance(obj, dict) and obj.get('v') in (4, 5, 6):
        expected.update({'stock_times', 'amount_return'})
    if isinstance(obj, dict) and obj.get('v') in (3, 4, 5, 6) and 'pos_reference' in obj:
        expected.add('pos_reference')
        ref = obj['pos_reference']
        if not isinstance(ref, str) or not ref.strip() or len(ref) > 256 or not ref.isprintable():
            raise ValueError('Invalid receipt number')
    # Optional Customer Info typed at the till. Never a reason to refuse a
    # sale: central keeps any text it gets, cut to the screen's limits.
    if isinstance(obj, dict):
        expected.update(k for k in CONTACT_FIELDS if k in obj)
        if 'salesperson' in obj:
            expected.add('salesperson')
            validate_salesperson(obj['salesperson'])
    if not isinstance(obj, dict) or set(obj) != expected:
        raise ValueError('Unexpected shape')
    if type(obj['v']) is not int or obj['v'] not in (1, 2, 3, 4, 5, 6) or not isinstance(obj['currency'], str) or not re.fullmatch('[A-Z]{3}', obj['currency']):
        raise ValueError('Invalid version or currency code')
    for field in ('event','order','shift'):
        if str(UUID(str(obj[field]))) != obj[field]:
            raise ValueError('Invalid UUID')
    shift_time(obj['sold_utc'])
    def number(v):
        if type(v) not in (float, int) or abs(v) > 10**10:
            raise ValueError('Invalid amount')
        d = Decimal(str(v))
        if not d.is_finite():
            raise ValueError('Nonfinite amount')
        return d
    def total(key, fields):
        rows = obj[key]
        minimum = 0 if key == 'payments' and due == 0 else 1
        if not isinstance(rows,list) or not minimum <= len(rows) <= 500:
            raise ValueError('Invalid items')
        result = Decimal(0)
        for row in rows:
            extra = ({'barcode'} if key == 'lines' else {'kind'}) if obj['v'] >= 2 else set()
            if obj['v'] >= 3 and key == 'lines':
                extra.update(['name', 'variant', 'options'])
            if obj['v'] >= 5 and key == 'lines':
                extra.update(['subtotal', 'tax_amount', 'taxes'])
            if obj['v'] >= 4 and key == 'payments':
                extra.add('paid_utc')
            # Odoo's order-wide discount: the register's discount product at a
            # negative price. Only sent with original tax snapshots.
            if obj['v'] >= 5 and key == 'lines' and isinstance(row, dict) and 'global_discount' in row:
                if row['global_discount'] is not True:
                    raise ValueError('Invalid global discount flag')
                extra.add('global_discount')
            if not isinstance(row, dict) or set(row) != set(fields) | extra:
                raise ValueError('Unexpected line')
            if 'taxes' in row:
                number(row['subtotal'])
                number(row['tax_amount'])
                taxes = row['taxes']
                if not isinstance(taxes, list) or len(taxes) > 64:
                    raise ValueError('Invalid tax list')
                seen = set()
                flags = {'price_include', 'include_base_amount', 'is_base_affected'}
                for tax in taxes:
                    if not isinstance(tax, dict) or set(tax) != flags | {'sync_uuid', 'rate', 'amount_type', 'sequence'}:
                        raise ValueError('Invalid tax snapshot')
                    uid = tax['sync_uuid']
                    if (not isinstance(uid, str) or str(UUID(uid)) != uid or uid in seen
                            or tax['amount_type'] not in ('percent', 'fixed', 'division')
                            or type(tax['sequence']) is not int
                            or any(type(tax[k]) is not bool for k in flags)):
                        raise ValueError('Invalid or duplicate tax')
                    seen.add(uid)
                    number(tax['rate'])
            identifiers = [row['key'], row.get('barcode', '')]
            if 'variant' in row:
                if not isinstance(row['name'], str) or not row['name'].strip() or len(row['name']) > 512:
                    raise ValueError('Invalid product name')
                for values in (row['variant'], row['options']):
                    if not isinstance(values, list) or len(values) > 64:
                        raise ValueError('Invalid attributes')
                    for pair in values:
                        if (not isinstance(pair, list) or len(pair) != 2 or
                                any(not isinstance(x, str) or not x.strip() or len(x) > 256 for x in pair)):
                            raise ValueError('Invalid attribute value')
            if any(not isinstance(v, str) or len(v) > 128 for v in identifiers) or ('name' not in row and not any(v.strip() for v in identifiers)):
                raise ValueError('Missing key')
            if 'kind' in row and row['kind'] not in ('cash', 'bank'):
                raise ValueError('Unsupported payment type')
            if 'paid_utc' in row:
                shift_time(row['paid_utc'])
            for name in fields[1:]:
                number(row[name])
            result += number(row['amount'])
        return result
    due = number(obj['total'])
    total('lines',['key','qty','unit','discount','amount'])
    total('payments',['key','amount'])
    if obj['v'] >= 4:
        validate_stock_times(obj['stock_times'], len(obj['lines']))
        if number(obj['amount_return']) < 0:
            raise ValueError('Invalid returned amount')
    number(obj['rounding'])
    # Totals are not compared: the till only sends a sale its Odoo completed,
    # and central copies its amounts as they are.
    if obj['v'] == 6:
        rule = obj['rounding_rule']
        if (not isinstance(rule, dict) or set(rule) != {'step', 'method', 'cash_only'}
                or rule['method'] not in ('HALF-UP', 'UP', 'DOWN')
                or type(rule['cash_only']) is not bool):
            raise ValueError('Invalid rounding rule')
        number(rule['step'])
    # Quantities, prices, discounts, refunds, free sales and which payment
    # method carries the change are not judged here either: Odoo already
    # accepted them on the till, and central copies them.
    return encode(obj)


def older_central_refuses(obj):
    """True when a central before POS Sync 18.0.22 would refuse this sale.

    Those versions refused sales Odoo accepts: change on a card, free sales
    with payments, unusual refunds, quantities, prices and discount lines.
    The till waits for central's upgrade instead of sending them.
    """
    due, lines, payments = obj['total'], obj['lines'], obj['payments']
    def flagged(line):
        return line.get('global_discount') is True
    discounts = [l for l in lines if flagged(l)]
    has_return = any(l['qty'] < 0 for l in lines)
    return bool(
        (due >= 0 and any(p['amount'] < 0 and p.get('kind') != 'cash' for p in payments))
        or (discounts and (len(discounts) == len(lines) or any(
            l['qty'] <= 0 or l['unit'] >= 0 or l['discount'] != 0 or l['amount'] > 0 for l in discounts)))
        or any(not l['qty'] or (l['unit'] < 0 and not flagged(l)) or not 0 <= l['discount'] <= 100
               or (l['qty'] < 0 and l['amount'] > 0) for l in lines)
        or (has_return and (obj['v'] < 5 or due == 0))
        or (due < 0 and (not has_return or sum(p['amount'] for p in payments) >= 0
                         or obj.get('amount_return') or any(p['amount'] > 0 for p in payments)))
        or (due == 0 and (obj.get('rounding') or obj.get('amount_return')
                          or any(p['amount'] != 0 for p in payments)
                          or any(l['amount'] != 0 for l in lines) and not discounts)))


def receipt(existing, payload):
    if existing is None:
        return 'staged'
    return 'duplicate' if existing == payload else 'conflict'
