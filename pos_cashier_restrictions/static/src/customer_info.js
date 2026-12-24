/** @odoo-module **/

import { Component, onMounted, useRef, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { patch } from "@web/core/utils/patch";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { makeAwaitable } from "@point_of_sale/app/store/make_awaitable_dialog";
import { _t } from "@web/core/l10n/translation";

export const NAME_MAX = 20;
export const PHONE_MAX = 11;

export function cleanName(value) {
    return (value || "").trim().slice(0, NAME_MAX);
}

export function cleanPhone(value) {
    return (value || "").replace(/\D/g, "").slice(0, PHONE_MAX);
}

/** Optional name and phone for one order. Both may be left empty. */
export class CustomerInfoPopup extends Component {
    static template = "pos_cashier_restrictions.CustomerInfoPopup";
    static components = { Dialog };
    static props = {
        name: { type: String, optional: true },
        phone: { type: String, optional: true },
        getPayload: Function,
        close: Function,
    };

    setup() {
        this.nameMax = NAME_MAX;
        this.phoneMax = PHONE_MAX;
        this.state = useState({
            name: cleanName(this.props.name),
            phone: cleanPhone(this.props.phone),
        });
        this.nameRef = useRef("name");
        onMounted(() => this.nameRef.el?.focus());
    }

    onPhoneInput(ev) {
        // Digits only: anything else typed or pasted is dropped at once.
        const phone = cleanPhone(ev.target.value);
        this.state.phone = phone;
        ev.target.value = phone;
    }

    onKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.save();
        }
    }

    save() {
        this.props.getPayload({ name: cleanName(this.state.name), phone: cleanPhone(this.state.phone) });
        this.props.close();
    }

    clear() {
        this.props.getPayload({ name: "", phone: "" });
        this.props.close();
    }
}

patch(PaymentScreen.prototype, {
    get customerInfoLabel() {
        const order = this.currentOrder;
        const parts = [order.contact_name, order.contact_phone].filter(Boolean);
        return parts.length ? parts.join(" · ") : "Customer Info";
    },

    async editCustomerInfo() {
        const order = this.currentOrder;
        const result = await makeAwaitable(this.dialog, CustomerInfoPopup, {
            name: order.contact_name || "",
            phone: order.contact_phone || "",
        });
        if (result && order === this.currentOrder) {
            order.contact_name = result.name || false;
            order.contact_phone = result.phone || false;
        }
    },
});
