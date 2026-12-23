def migrate(cr, version):
    # Older clones may already share Central UUIDs without any local sync history.
    cr.execute("UPDATE product_template SET sync_linked = TRUE WHERE sync_linked IS NOT TRUE")
