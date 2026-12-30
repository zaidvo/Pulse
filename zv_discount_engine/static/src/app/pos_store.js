/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { PosStore } from "@point_of_sale/app/store/pos_store";
import { zvRound } from "./pos_order_line";

patch(PosStore.prototype, {
    async addLineToOrder(vals, order, opts = {}, configure = true) {
        const product =
            typeof vals.product_id === "number"
                ? this.data.models["product.product"].get(vals.product_id)
                : vals.product_id;
        const discount = zvRound(product?.zv_pos_discount || 0);
        const skip =
            !discount ||
            "discount" in vals || // imported lines bring their own discount
            vals.qty < 0 ||
            product.isCombo() || // combos are not supported yet
            product.id === this.config.tip_product_id?.id ||
            product.id === this.config.discount_product_id?.id;
        if (!skip) {
            vals = { ...vals, discount, zv_product_discount: discount, zv_manual_discount: 0 };
        }
        return await super.addLineToOrder(vals, order, opts, configure);
    },

    async setDiscountFromUI(line, val) {
        const allowed = zvRound(100 - (line.zv_product_discount || 0));
        if (Number(val) > allowed) {
            this.notification.add(
                _t("Total discount cannot exceed 100%. Maximum manual discount is %s%.", allowed),
                { type: "warning" }
            );
        }
        return await super.setDiscountFromUI(line, val);
    },
});
