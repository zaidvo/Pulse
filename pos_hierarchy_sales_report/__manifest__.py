{
    "name": "POS Sales Report by Product Hierarchy",
    "version": "18.0.1.0.0",
    "category": "Point of Sale",
    "summary": "POS sales reporting and PDF summary by Division, Department, Category, Subcategory, and Product",
    "author": "Zaid Vohra",
    "license": "LGPL-3",
    "depends": ["point_of_sale", "product_hierarchy"],
    "data": [
        "security/pos_hierarchy_sales_security.xml",
        "security/ir.model.access.csv",
        "views/pos_hierarchy_sales_report_views.xml",
    ],
    "installable": True,
}
