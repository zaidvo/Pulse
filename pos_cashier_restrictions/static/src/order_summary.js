/** @odoo-module **/

import { OrderSummary } from "@point_of_sale/app/screens/product_screen/order_summary/order_summary";
import { patch } from "@web/core/utils/patch";
import { ProductScreen } from "@point_of_sale/app/screens/product_screen/product_screen";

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

// Tills cannot change a product's price. The Price key is taken out of the
// layout (it stays in the list, so Odoo still lays the keypad out in four
// columns) and % grows into its space, closing the Qty / % group.
patch(ProductScreen.prototype, {
    getNumpadButtons() {
        const buttons = super.getNumpadButtons(...arguments);
        if (!this.pos.config.hide_till_actions_and_customer) {
            return buttons;
        }
        return buttons.map((button) => {
            if (button.value === "price") {
                return { ...button, disabled: true, class: `${button.class} d-none` };
            }
            if (button.value === "discount") {
                const style = button.class.replace("my-0", "mt-0").replace("border-bottom", "");
                return { ...button, class: `${style} rounded-bottom till-tall-key` };
            }
            return button;
        });
    },

    onNumpadClick(buttonValue) {
        if (buttonValue === "price" && this.pos.config.hide_till_actions_and_customer) {
            return;
        }
        return super.onNumpadClick(...arguments);
    },
});
