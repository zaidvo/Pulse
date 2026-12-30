{
    "name": "ZV Discount Engine",
    "version": "18.0.1.0.0",
    "category": "Point of Sale",
    "summary": "Product discount plus cashier discount in POS, stored and shown separately",
    "author": "Zaid Vohra",
    "license": "LGPL-3",
    "depends": ["point_of_sale"],
    "data": [
        "security/zv_discount_security.xml",
        "security/ir.model.access.csv",
        "views/product_views.xml",
        "views/pos_order_views.xml",
        "views/account_move_views.xml",
        "views/report_invoice.xml",
        "views/pos_discount_report_views.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "zv_discount_engine/static/src/app/*.js",
            "zv_discount_engine/static/src/xml/*.xml",
        ],
        "point_of_sale.customer_display_assets": [
            "zv_discount_engine/static/src/app/orderline_props.js",
            "zv_discount_engine/static/src/xml/orderline.xml",
        ],
    },
    "installable": True,
}
