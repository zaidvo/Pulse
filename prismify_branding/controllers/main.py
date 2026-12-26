from markupsafe import Markup

from odoo.addons.web.controllers.database import Database
from odoo.addons.web.controllers.webmanifest import WebManifest


class PrismifyWebManifest(WebManifest):

    def _get_webmanifest(self):
        manifest = super()._get_webmanifest()
        if not manifest.get('name') or manifest.get('name') == 'Odoo':
            manifest['name'] = 'PrismifyCore-POS'
        manifest['icons'] = [
            {
                'src': '/prismify_branding/static/src/img/icon-192x192.png',
                'sizes': '192x192',
                'type': 'image/png',
            },
            {
                'src': '/prismify_branding/static/src/img/icon-512x512.png',
                'sizes': '512x512',
                'type': 'image/png',
            },
        ]
        return manifest

    def _icon_path(self):
        return 'prismify_branding/static/src/img/icon-192x192.png'


class PrismifyDatabase(Database):

    def _render_template(self, **d):
        rendered = super()._render_template(**d)
        if isinstance(rendered, str):
            html = (
                str(rendered)
                .replace('<title>Odoo</title>', '<title>PrismifyCore-POS</title>')
                .replace('/web/static/img/favicon.ico', '/prismify_branding/static/src/img/favicon.ico')
                .replace(
                    '<img src="/web/static/img/logo2.png" class="img-fluid d-block mx-auto"/>',
                    '<img src="/prismify_branding/static/src/img/logo.png" alt="PrismifyCore-POS" class="img-fluid d-block mx-auto my-3" style="max-height:110px;"/>',
                )
                .replace('/web/static/img/logo2.png', '/prismify_branding/static/src/img/logo.png')
                .replace('your Odoo database manager', 'your PrismifyCore-POS database manager')
            )
            return Markup(html)
        return rendered
