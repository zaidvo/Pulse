/** @odoo-module */
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { patch } from "@web/core/utils/patch";
import { roundPrecision } from "@web/core/utils/numbers";
import { useState, Component, xml } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";

patch(PosOrder.prototype, {
    export_for_printing(baseUrl, headerData) {
        const result = super.export_for_printing(baseUrl, headerData);
        const company = this.company || {};
        const addressParts = [
            company.street,
            company.street2,
            company.city,
            company.state_id?.name,
            company.zip,
            company.country_id?.name,
        ].filter(Boolean);
        const partner = this.get_partner ? this.get_partner() : this.partner_id;
        const contactName = (this.contact_name || "").trim();
        const contactPhone = (this.contact_phone || "").trim();

        const rounding = this.currency?.rounding || 0.01;
        const sortedLines = this.getSortedOrderlines ? this.getSortedOrderlines() : (this.lines || []);
        const enrichedLines = (result.orderlines || []).map((lineData, idx) => {
            const line = sortedLines[idx];
            if (!line || !line.get_all_prices) {
                return lineData;
            }
            const prices = line.get_all_prices();
            const originalAmount = roundPrecision(prices.priceWithTaxBeforeDiscount, rounding);
            const finalAmount = roundPrecision(prices.priceWithTax, rounding);
            const discountAmount = roundPrecision(originalAmount - finalAmount, rounding);
            const hasDiscount = Math.abs(discountAmount) >= rounding / 2;
            let productDiscAmount = 0;
            let manualDiscAmount = 0;
            if (hasDiscount && line.zvHasSplit && line.zvHasSplit() && line.discount) {
                productDiscAmount = roundPrecision(
                    (discountAmount * (line.zv_product_discount || 0)) / line.discount,
                    rounding
                );
                manualDiscAmount = roundPrecision(discountAmount - productDiscAmount, rounding);
            }
            return {
                ...lineData,
                line_has_discount: hasDiscount,
                line_original_amount: originalAmount,
                line_discount_amount: discountAmount,
                line_product_discount_amount: productDiscAmount,
                line_manual_discount_amount: manualDiscAmount,
            };
        });

        return {
            ...result,
            orderlines: enrichedLines,
            zad_logo_url: "/custom_receipts_for_pos/static/src/img/zad_receipt_logo.png?v=2",
            prismify_logo_url: "/custom_receipts_for_pos/static/src/img/prismify_logo.png",
            company_address: addressParts.join(", "),
            till_name: this.config?.name || "",
            salesperson_name: this.salesperson_id?.name || "",
            customer_name: contactName || partner?.name || "",
            customer_phone: contactPhone || partner?.phone || partner?.mobile || "",
        };
    },
});

patch(OrderReceipt.prototype, {
    setup() {
        super.setup();
        this.state = useState({
            template: true,
        });
        this.pos = useState(useService("pos"));
    },
    get templateProps() {
        const order = this.pos.get_order();
        const receipt = this.props.data || (order ? order.export_for_printing(this.pos.base_url, {}) : {});
        return {
            data: this.props.data,
            order: order,
            receipt: receipt,
            orderlines: this.props.data.orderlines,
            paymentlines: receipt.paymentlines || [],
            formatCurrency: this.props.formatCurrency,
        };
    },
    get templateComponent() {
        const designXml = this.pos.config.design_receipt;
        return class extends Component {
            setup() {}
            static template = xml`${designXml}`;
        };
    },
    get isTrue() {
        return Boolean(this.env.services.pos.config.is_custom_receipt && this.env.services.pos.config.design_receipt);
    },
});
