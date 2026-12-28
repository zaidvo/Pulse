from . import bridge
from . import monitor
from . import sync_key
from . import tax_identity


def post_init_hook(env):
    tax_identity.initialize_taxes(env.cr)
