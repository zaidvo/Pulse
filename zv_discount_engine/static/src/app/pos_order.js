/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { roundPrecision } from "@web/core/utils/numbers";
import { PosOrder } from "@point_of_sale/app/models/pos_order";

patch(PosOrder.prototype, {
    export_for_printing(baseUrl, headerData) {
        const rounding = this.currency.rounding;
        let product = 0;
        let manual = 0;
        for (const line of this.lines) {
            if (!line.zvHasSplit()) {
                continue;
            }
            const prices = line.get_all_prices();
            const amount = prices.priceWithTaxBeforeDiscount - prices.priceWithTax;
            const part = roundPrecision(
                (amount * (line.zv_product_discount || 0)) / line.discount,
                rounding
            );
            product += part;
            manual += roundPrecision(amount - part, rounding);
        }
        return {
            ...super.export_for_printing(baseUrl, headerData),
            zv_product_discount_total: roundPrecision(product, rounding),
            zv_manual_discount_total: roundPrecision(manual, rounding),
        };
    },
});
