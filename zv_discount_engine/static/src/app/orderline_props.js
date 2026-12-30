/** @odoo-module **/

import { Orderline } from "@point_of_sale/app/generic_components/orderline/orderline";

Object.assign(Orderline.props.line.shape, {
    zvProductDiscount: { type: String, optional: true },
    zvManualDiscount: { type: String, optional: true },
});
