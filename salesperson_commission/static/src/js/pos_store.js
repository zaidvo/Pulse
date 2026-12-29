/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { PosStore } from "@point_of_sale/app/store/pos_store";
import { SelectionPopup } from "@point_of_sale/app/utils/input_popups/selection_popup";
import { makeAwaitable } from "@point_of_sale/app/store/make_awaitable_dialog";

patch(PosStore.prototype, {
    getEligibleSalespeople() {
        const employeeModel = this.models["hr.employee.public"];
        if (!employeeModel) {
            return [];
        }
        return employeeModel
            .filter((employee) => employee.eligible_for_commission)
            .sort((a, b) => (a.name || "").localeCompare(b.name || ""));
    },

    async selectSalesperson() {
        const order = this.get_order();
        if (!order) {
            return;
        }
        const currentSalesperson = order.salesperson_id;
        const eligibleEmployees = this.getEligibleSalespeople();

        if (!eligibleEmployees.length && !currentSalesperson) {
            this.notification.add(
                _t("No employees are marked as eligible for commission."),
                { type: "warning" }
            );
            return;
        }

        const selectionList = eligibleEmployees.map((employee) => ({
            id: employee.id,
            label: employee.name,
            isSelected: Boolean(
                currentSalesperson && employee.id === currentSalesperson.id
            ),
            item: employee,
        }));

        if (currentSalesperson) {
            selectionList.unshift({
                id: -1,
                label: _t("None"),
                isSelected: false,
                item: "none",
            });
        }

        const selected = await makeAwaitable(this.dialog, SelectionPopup, {
            title: _t("Select Salesperson"),
            list: selectionList,
        });

        if (!selected) {
            return;
        }

        if (selected === "none") {
            order.update({ salesperson_id: false });
            return;
        }

        order.update({ salesperson_id: selected });
    },
});
