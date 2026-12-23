"""Multi-till safety guards (#1, #2, #5):
- #1: Reject duplicate config or code in POS_SYNC_DEVICES.
- #2: Serialize concurrent duplicate pushes/openings by event UUID via Postgres advisory lock
      and convert IntegrityError races into clean idempotent duplicate replies.
- #5: Propagate triggering Till device code into context for central.stock.alert attribution.
"""
import json
import logging
import os

import psycopg2
from odoo import api, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


def validate_devices_config(raw_devices=None):
    """Ensure POS_SYNC_DEVICES has unique pos.config IDs and unique device codes."""
    if raw_devices is None:
        raw_devices = os.environ.get('POS_SYNC_DEVICES', '{}')
    try:
        devices = json.loads(raw_devices or '{}')
    except (TypeError, ValueError) as exc:
        raise UserError(f'Invalid POS_SYNC_DEVICES JSON: {exc}') from exc
    if not isinstance(devices, dict):
        raise UserError('POS_SYNC_DEVICES must be a JSON object')

    seen_configs = {}
    seen_codes = {}
    for uid_key, cfg in devices.items():
        if not isinstance(cfg, dict):
            raise UserError(f'Invalid device entry for user {uid_key}')
        config_id = cfg.get('config')
        code = str(cfg.get('code') or '').strip().casefold()
        if config_id in seen_configs:
            raise UserError(
                f'POS_SYNC_DEVICES misconfiguration: pos.config {config_id} is assigned to '
                f'both user {seen_configs[config_id]} and user {uid_key}.'
            )
        if code and code in seen_codes:
            raise UserError(
                f'POS_SYNC_DEVICES misconfiguration: device code "{cfg.get("code")}" is assigned to '
                f'both user {seen_codes[code]} and user {uid_key}.'
            )
        seen_configs[config_id] = uid_key
        if code:
            seen_codes[code] = uid_key
    return devices


class PosSyncStageIdempotencyGuard(models.Model):
    _inherit = 'pos.sync.stage'

    @api.model
    def _lock_event_uuid(self, event_uuid):
        """Acquire a transaction-scoped Postgres advisory lock for an event UUID."""
        if event_uuid:
            self.env.cr.execute(
                "SELECT pg_advisory_xact_lock(hashtext('pos_sync_event'), hashtext(%s))",
                [str(event_uuid)],
            )

    @api.model
    def _receive(self, device, obj, payload):
        validate_devices_config()
        self._lock_event_uuid(obj.get('event'))
        self._lock_event_uuid(obj.get('order'))
        ctx_self = self.with_context(central_stock_origin=device.get('code') or 'Till')
        try:
            return super(PosSyncStageIdempotencyGuard, ctx_self)._receive(device, obj, payload)
        except psycopg2.IntegrityError:
            _logger.warning(
                'Concurrent duplicate sale race caught for event=%s order=%s; resolving idempotently',
                obj.get('event'), obj.get('order'),
            )
            old = self.sudo().search(
                ['|', ('event', '=', obj.get('event')), ('sale', '=', obj.get('order'))],
                limit=1,
            )
            if old and old.origin == device.get('code') and old.order_id:
                return {'status': 'duplicate', 'order_id': old.order_id.id}
            return {'status': 'conflict'}

    @api.model
    def _receive_opening(self, device, obj):
        validate_devices_config()
        self._lock_event_uuid(obj.get('event'))
        ctx_self = self.with_context(central_stock_origin=device.get('code') or 'Till')
        try:
            return super(PosSyncStageIdempotencyGuard, ctx_self)._receive_opening(device, obj)
        except psycopg2.IntegrityError:
            _logger.warning(
                'Concurrent duplicate opening race caught for event=%s; resolving idempotently',
                obj.get('event'),
            )
            old = self.sudo().search([('event', '=', obj.get('event'))], limit=1)
            if old and old.origin == device.get('code') and old.session_id:
                return {'status': 'duplicate', 'session_id': old.session_id.id}
            return {'status': 'conflict'}
