/** @odoo-module **/

import { OrderSummary } from "@point_of_sale/app/screens/product_screen/order_summary/order_summary";
import { patch } from "@web/core/utils/patch";

patch(OrderSummary.prototype, {
    removeTillLine(line) {
        const order = this.currentOrder;
        if (!this.pos.config.hide_till_actions_and_customer || order.state !== "draft" ||
            !order.lines.some((item) => item.uuid === line.uuid)) {
            return;
        }
        clearTimeout(this.singleClick);
        this.numberBuffer.reset();
        this.pos.selectOrderLine(order, line);
        // Reuse Odoo's Backspace path, including quantity restrictions and combo handling.
        return this.updateSelectedOrderline({ buffer: null, key: "Backspace" });
    },
});
