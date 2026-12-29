/** @odoo-module **/

import "@mail/core/public_web/messaging_menu";
import { registry } from "@web/core/registry";

const systray = registry.category("systray");
if (systray.contains("mail.messaging_menu")) {
    systray.remove("mail.messaging_menu");
}
