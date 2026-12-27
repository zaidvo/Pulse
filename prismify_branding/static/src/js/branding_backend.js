/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { patch } from "@web/core/utils/patch";
import { WebClient } from "@web/webclient/webclient";
import {
    ClientErrorDialog,
    ErrorDialog,
    RPCErrorDialog,
    RedirectWarningDialog,
    WarningDialog,
} from "@web/core/errors/error_dialogs";

const BRAND = "PrismifyCore-POS";

// 1. Browser tab title: replace "Odoo" with "PrismifyCore-POS"
patch(WebClient.prototype, {
    setup() {
        super.setup();
        this.title.setParts({ zopenerp: BRAND });
    },
});

// 2. Remove Odoo external links from top-right user menu
const userMenuRegistry = registry.category("user_menuitems");
for (const key of ["documentation", "support", "odoo_account"]) {
    if (userMenuRegistry.contains(key)) {
        userMenuRegistry.remove(key);
    }
}

// 3. Replace "Odoo ..." titles on error and warning popups
ErrorDialog.title = _t("PrismifyCore-POS Error");
ClientErrorDialog.title = _t("PrismifyCore-POS Client Error");

patch(RPCErrorDialog.prototype, {
    inferTitle() {
        super.inferTitle();
        if (this.title && typeof this.title === "string") {
            this.title = this.title.replace(/\bOdoo\b/g, BRAND);
        }
    },
});

patch(WarningDialog.prototype, {
    inferTitle() {
        const title = super.inferTitle();
        return typeof title === "string" ? title.replace(/\bOdoo\b/g, BRAND) : title;
    },
});

patch(RedirectWarningDialog.prototype, {
    setup() {
        super.setup();
        if (this.title && typeof this.title === "string") {
            this.title = this.title.replace(/\bOdoo\b/g, BRAND);
        }
    },
});
