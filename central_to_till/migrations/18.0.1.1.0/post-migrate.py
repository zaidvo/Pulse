from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # The original XML was noupdate, so removing it alone leaves the old job active.
    env = api.Environment(cr, SUPERUSER_ID, {})
    job = env.ref('central_to_till.ir_cron_central_to_till_pull', raise_if_not_found=False)
    if job:
        job.unlink()
