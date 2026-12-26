# POS Cashier Security

Users with **POS Cashier (restricted)** see only Point of Sale > Dashboard. Other apps,
their menus and their URLs are blocked. POS functionality is not restricted.

Users with **Restrict Debug Mode** (a separate group) cannot activate Odoo developer/debug
mode; `?debug=...` is silently stripped and cleared from their session.

System administrators are exempt from both groups.

This hides screens. It does not block direct RPC calls; normal Odoo access rights apply.

## Test
Upgrade with `-u cashier_outside_pos_ui --test-enable --test-tags /cashier_outside_pos_ui`
(without `--no-http`). Refused requests are logged as `Cashier blocked`.
