/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { parseFloat } from "@web/views/fields/parsers";
import { PosOrderline } from "@point_of_sale/app/models/pos_order_line";

const same = (a, b) => Math.abs((a || 0) - (b || 0)) < 0.001;
export const zvRound = (value) => Math.round(value * 100) / 100;

// Line being tested for a merge: core refuses to merge any discounted line.
let mergingUuid = null;

function toNumber(value) {
    if (typeof value === "number") {
        return value;
    }
    try {
        return parseFloat("" + value) || 0;
    } catch {
        return 0;
    }
}

patch(PosOrderline.prototype, {
    // True only when the stored split still adds up to the total discount.
    zvHasSplit() {
        const sum = (this.zv_product_discount || 0) + (this.zv_manual_discount || 0);
        return sum > 0 && same(sum, this.discount);
    },

    // Every caller of set_discount is the cashier, so the value is the MANUAL part.
    set_discount(discount) {
        // An old line with a plain discount and no split keeps default behaviour.
        if (this.discount && !this.zvHasSplit()) {
            return super.set_discount(discount);
        }
        const product = this.zv_product_discount || 0;
        const manual = Math.min(Math.max(toNumber(discount), 0), 100 - product);
        this.zv_manual_discount = zvRound(manual);
        super.set_discount(zvRound(product + manual));
        this.setDirty();
    },

    get_discount() {
        return mergingUuid === this.uuid ? 0 : super.get_discount();
    },

    can_be_merged_with(orderline) {
        if (!this.zvHasSplit() && !orderline.zvHasSplit()) {
            return super.can_be_merged_with(orderline);
        }
        const matches =
            this.zvHasSplit() &&
            orderline.zvHasSplit() &&
            same(this.zv_product_discount, orderline.zv_product_discount) &&
            same(this.zv_manual_discount, orderline.zv_manual_discount);
        if (!matches) {
            return false;
        }
        mergingUuid = this.uuid;
        try {
            return super.can_be_merged_with(orderline);
        } finally {
            mergingUuid = null;
        }
    },

    getDisplayData() {
        const split = this.zvHasSplit();
        return {
            ...super.getDisplayData(),
            zvProductDiscount: split ? String(zvRound(this.zv_product_discount || 0)) : "",
            zvManualDiscount: split ? String(zvRound(this.zv_manual_discount || 0)) : "",
        };
    },
});
