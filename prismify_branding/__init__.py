import base64

from odoo.tools.misc import file_open

from . import controllers


def post_init_hook(env):
    # 1. Default PWA / Web App Name
    env['ir.config_parameter'].sudo().set_param('web.web_app_name', 'PrismifyCore-POS')

    # 2. Load PF logo once
    with file_open('prismify_branding/static/src/img/logo.png', 'rb') as fh:
        logo_b64 = base64.b64encode(fh.read())

    # 3. Rename & rebrand OdooBot
    bot = env.ref('base.partner_root', raise_if_not_found=False)
    if bot:
        bot.sudo().write({
            'name': 'PrismifyCore-POS Bot',
            'image_1920': logo_b64,
        })

    # 4. Set favicon (muk_web_theme) & company logo on companies
    companies = env['res.company'].sudo().search([])
    for company in companies:
        vals = {'logo': logo_b64}
        if 'favicon' in company._fields:
            vals['favicon'] = logo_b64
        company.write(vals)
