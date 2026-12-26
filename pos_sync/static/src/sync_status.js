/** @odoo-module **/

import { Component, onMounted, onWillUnmount, useState } from "@odoo/owl";
import { Navbar } from "@point_of_sale/app/navbar/navbar";
import { Dialog } from "@web/core/dialog/dialog";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";

class SyncDetails extends Component {
    static template = "pos_sync.Details";
    static components = { Dialog };
    static props = { close: Function, channel: String, configId: Number };
    setup() {
        this.orm = useService("orm");
        this.state = useState({ busy: false, error: false, data: null, more: false });
        onMounted(() => this.refresh());
    }
    async refresh() {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const result = await this.orm.call("pos.config", "till_sync_status", [[this.props.configId], true]);
            this.state.data = result[this.props.channel];
            this.state.error = !this.state.data;
        } catch {
            this.state.error = true;
        } finally {
            this.state.busy = false;
        }
    }
    time(value) {
        return formatDateTime(deserializeDateTime(value));
    }
}

patch(Navbar.prototype, {
    setup() {
        super.setup(...arguments);
        const orm = useService("orm");
        this.syncDialog = useService("dialog");
        this.tillStatus = useState({ data: {}, error: false });
        let timer, checking = false, stopped = false;
        const check = async () => {
            if (checking || stopped || document.hidden) {
                return;
            }
            checking = true;
            try {
                const data = await orm.call("pos.config", "till_sync_status", [[this.pos.config.id]]);
                this.tillStatus.data = data;
                this.tillStatus.error = false;
                if (!data.sales) {
                    stopped = true;
                    clearInterval(timer);
                }
            } catch {
                this.tillStatus.error = true;
            } finally {
                checking = false;
            }
        };
        onMounted(() => {
            timer = setInterval(check, 30000);
            window.addEventListener("focus", check);
            check();
        });
        onWillUnmount(() => {
            stopped = true;
            clearInterval(timer);
            window.removeEventListener("focus", check);
        });
    },
    get syncTone() {
        if (this.tillStatus.error) {
            return "danger";
        }
        const tones = Object.values(this.tillStatus.data).map((item) => item.tone);
        return ["danger", "warning"].find((tone) => tones.includes(tone)) || "success";
    },
    get syncCount() {
        return Object.values(this.tillStatus.data).reduce((sum, item) => sum + (item.count || 0), 0);
    },
    openSyncDetails(channel) {
        this.syncDialog.add(SyncDetails, { channel, configId: this.pos.config.id });
    },
});
