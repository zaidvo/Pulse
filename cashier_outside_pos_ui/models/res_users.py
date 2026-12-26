from odoo import SUPERUSER_ID, models
from odoo.exceptions import AccessDenied, AccessError


class ResUsers(models.Model):
    _inherit = 'res.users'

    def _is_pos_cashier(self):
        self.ensure_one()
        # System administrators are never restricted, to avoid locking yourself out.
        return (self.has_group('cashier_outside_pos_ui.group_pos_cashier')
                and not self.has_group('base.group_system'))

    def _is_debug_restricted(self):
        self.ensure_one()
        return (self.has_group('cashier_outside_pos_ui.restrict_debug_mode')
                and not self.has_group('base.group_system'))

    def _set_password(self):
        # Every password change ends here: preferences, wizard, portal, reset link, RPC.
        if self.env.uid != SUPERUSER_ID and not self.env.user.has_group('base.group_erp_manager'):
            if any(user._is_pos_cashier() for user in self):
                raise AccessError('Only an administrator can change a cashier password.')
        return super()._set_password()

    def _check_credentials(self, credential, env):
        # XML-RPC and JSON-RPC logins are non-interactive: cashiers only use the browser.
        if not (env or {}).get('interactive', True) and self.env.user._is_pos_cashier():
            raise AccessDenied()
        return super()._check_credentials(credential, env)
