/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import {
    ClientErrorDialog,
    ErrorDialog,
    RPCErrorDialog,
    RedirectWarningDialog,
    WarningDialog,
} from "@web/core/errors/error_dialogs";

const BRAND = "PrismifyCore-POS";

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
