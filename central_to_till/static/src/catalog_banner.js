/** @odoo-module **/

import { onMounted, onWillUnmount, useState } from "@odoo/owl";
import { Navbar } from "@point_of_sale/app/navbar/navbar";
import { ProductScreen } from "@point_of_sale/app/screens/product_screen/product_screen";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";

patch(Navbar.prototype, {
    setup() {
        super.setup(...arguments);
        this.catalogNotice = useState({ pending: false, busy: false, error: false });
        const loaded = this.pos.config.till_catalog_revision;
        if (!loaded) {
            return;
        }
        const bus = useService("bus_service");
        const orm = useService("orm");
        const topic = `${odoo.access_token}-TILL_CATALOG_UPDATED`;
        const notify = ({ revision }) => {
            if (revision > loaded) {
                this.catalogNotice.pending = true;
            }
        };
        this.readTillRevision = async () => {
            const [config] = await orm.read("pos.config", [this.pos.config.id], ["till_catalog_revision"]);
            return config.till_catalog_revision;
        };
        let checking = false;
        const check = async () => {
            if (checking || this.catalogNotice.pending || document.hidden) {
                return;
            }
            checking = true;
            try {
                notify({ revision: await this.readTillRevision() });
            } catch {
                // A disconnected till can continue selling. Check again on reconnect.
            } finally {
                checking = false;
            }
        };
        let timer;
        onMounted(() => {
            bus.subscribe(topic, notify);
            window.addEventListener("focus", check);
            timer = setInterval(check, 60000);
            check();
        });
        onWillUnmount(() => {
            bus.unsubscribe(topic, notify);
            window.removeEventListener("focus", check);
            clearInterval(timer);
        });
    },

    get catalogRefreshBlocked() {
        return this.pos.mainScreen.component !== ProductScreen ||
            this.pos.get_open_orders().some((order) => order.lines.length || order.payment_ids.length) ||
            // After payment Odoo can retain the temporary ID of a now-saved order.
            [...this.pos.syncingOrders].some((id) => this.pos.models["pos.order"].get(id)) ||
            Object.values(this.pos.getPendingOrder()).some((orders) => orders.length);
    },

    async refreshTillCatalog() {
        if (this.catalogRefreshBlocked || this.catalogNotice.busy) {
            return;
        }
        this.catalogNotice.busy = true;
        try {
            await this.readTillRevision();
            if (!this.catalogRefreshBlocked) {
                window.location.reload();
            }
        } catch {
            this.catalogNotice.error = true;
        } finally {
            this.catalogNotice.busy = false;
        }
    },
});
