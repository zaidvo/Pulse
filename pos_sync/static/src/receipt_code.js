/** @odoo-module **/

import { PosStore } from "@point_of_sale/app/store/pos_store";
import { patch } from "@web/core/utils/patch";

patch(PosStore.prototype, {
    generate_unique_id() {
        // Odoo uses this once for both the printed reference and the order name.
        const reference = super.generate_unique_id();
        const code = this.config.sync_receipt_code;
        return code ? `${code}-${reference}` : reference;
    },
});
