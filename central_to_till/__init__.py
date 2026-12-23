from . import models
from . import controllers


def post_init_hook(env):
    """Ensure every pre-existing synced master record has a unique sync_uuid."""
    models.tax_sync.initialize_taxes(env.cr)
    tables = (
        'pos_category',
        'product_attribute',
        'product_attribute_value',
        'product_template',
        'product_product',
    )
    for table in tables:
        env.cr.execute(f"""
            UPDATE {table}
               SET sync_uuid = gen_random_uuid()::text
             WHERE sync_uuid IS NULL
                OR sync_uuid IN (
                    SELECT sync_uuid FROM {table}
                    WHERE sync_uuid IS NOT NULL
                    GROUP BY sync_uuid HAVING count(*) > 1
                )
        """)
    models.catalog_hooks.initialize_packaging(env.cr)
    models.catalog_hooks.initialize_tags(env.cr)
