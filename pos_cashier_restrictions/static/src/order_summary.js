/** @odoo-module **/

import { OrderSummary } from "@point_of_sale/app/screens/product_screen/order_summary/order_summary";
import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";

patch(OrderSummary.prototype, {
    setup() {
        super.setup(...arguments);
        this.notification = useService("notification");
    },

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

    isTillDiscountLine(line) {
        const product = this.pos.config.discount_product_id;
        return Boolean(this.pos.config.hide_till_actions_and_customer && line && product &&
            line.product_id?.id === product.id);
    },

    async updateSelectedOrderline({ buffer, key }) {
        const line = this.pos.get_order()?.get_selected_orderline();
        // The Global Discount line is always qty 1 at the price Odoo computed.
        // Qty, %, Price, +/- or typed digits on it would change the discount
        // behind the cashier's back, so only removing it is allowed
        // (Backspace on an empty buffer, or the line's remove button).
        if (this.isTillDiscountLine(line) &&
            !(buffer === null && this.pos.numpadMode === "quantity")) {
            this.numberBuffer.reset();
            this.notification.add(_t("Press Discount to change the order discount"), {
                type: "warning",
            });
            return;
        }
        return super.updateSelectedOrderline(...arguments);
    },
});
