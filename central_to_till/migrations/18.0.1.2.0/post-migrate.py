def migrate(cr, version):
    # Retain history without replaying obsolete adjustments or marking them applied.
    cr.execute("""
        UPDATE central_sync_error
           SET state = 'resolved', next_retry_at = NULL,
               last_error = 'Stock sync retired. No adjustment applied.'
         WHERE model_name = 'stock.quant' AND state IN ('pending', 'failed')
    """)
