/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { TicketScreen } from "@point_of_sale/app/screens/ticket_screen/ticket_screen";

patch(TicketScreen.prototype, {
    // Core copies only "discount" to refund lines; copy the split as well.
    async onDoRefund() {
        await super.onDoRefund(...arguments);
        for (const line of this.pos.get_order()?.lines || []) {
            const original = line.refunded_orderline_id;
            if (original && line.discount === original.discount) {
                line.zv_product_discount = original.zv_product_discount || 0;
                line.zv_manual_discount = original.zv_manual_discount || 0;
                line.setDirty();
            }
        }
    },
});
