"""Transport-independent validation for a restricted pilot."""
import json
import re
from datetime import datetime
from uuid import UUID
from decimal import Decimal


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
            or type(obj['cash']) not in (float, int) or not 0 <= obj['cash'] <= 10**10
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
        if (not isinstance(pick, dict) or set(pick) != {'transfer', 'moves'}
                or not isinstance(pick['moves'], list)):
            raise ValueError('Invalid stock transfer')
        shift_time(pick['transfer'])
        for move in pick['moves']:
            if (not isinstance(move, dict) or set(move) != {'product_line', 'move', 'lines'}
                    or type(move['product_line']) is not int or not 0 <= move['product_line'] < line_count
                    or not isinstance(move['lines'], list)):
                raise ValueError('Invalid stock move')
            shift_time(move['move'])
            for date in move['lines']:
                shift_time(date)


def validate(obj):
    expected = {'v','event','order','shift','sold_utc','currency','lines','payments','total','rounding'}
    if isinstance(obj, dict) and obj.get('v') == 4:
        expected.update({'stock_times', 'amount_return'})
    if isinstance(obj, dict) and obj.get('v') in (3, 4) and 'pos_reference' in obj:
        expected.add('pos_reference')
        ref = obj['pos_reference']
        if not isinstance(ref, str) or not ref.strip() or len(ref) > 256 or not ref.isprintable():
            raise ValueError('Invalid receipt number')
    if not isinstance(obj, dict) or set(obj) != expected:
        raise ValueError('Unexpected shape')
    if obj['v'] not in (1, 2, 3, 4) or not isinstance(obj['currency'], str) or not re.fullmatch('[A-Z]{3}', obj['currency']):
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
        if not isinstance(rows,list) or not 1 <= len(rows) <= 500:
            raise ValueError('Invalid items')
        result = Decimal(0)
        for row in rows:
            extra = ({'barcode'} if key == 'lines' else {'kind'}) if obj['v'] >= 2 else set()
            if obj['v'] >= 3 and key == 'lines':
                extra.update(['name', 'variant', 'options'])
            if obj['v'] == 4 and key == 'payments':
                extra.add('paid_utc')
            if not isinstance(row, dict) or set(row) != set(fields) | extra:
                raise ValueError('Unexpected line')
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
                if number(row['amount']) < 0 and row['kind'] != 'cash':
                    raise ValueError('Only cash change is supported')
            for name in fields[1:]:
                number(row[name])
            result += number(row['amount'])
        return result
    due = number(obj['total'])
    lines = total('lines',['key','qty','unit','discount','amount'])
    paid = total('payments',['key','amount'])
    if obj['v'] == 4:
        validate_stock_times(obj['stock_times'], len(obj['lines']))
        if number(obj['amount_return']) < 0:
            raise ValueError('Invalid returned amount')
    if number(obj['rounding']) != 0 or due <= 0 or abs(due-lines)>Decimal('0.01') or abs(due-paid)>Decimal('0.01'):
        raise ValueError('Totals need review')
    if any(x['qty'] <= 0 for x in obj['lines']):
        raise ValueError('Refund requires review')
    return encode(obj)


def receipt(existing, payload):
    if existing is None:
        return 'staged'
    return 'duplicate' if existing == payload else 'conflict'
