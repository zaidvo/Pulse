from collections import defaultdict

from odoo import _, fields, models, tools

HIERARCHY_LEVELS = [
    ("division_id", "Division"),
    ("department_id", "Department"),
    ("custom_category_id", "Category"),
    ("subcategory_id", "Subcategory"),
    ("product_id", "Product"),
]
LEVEL_KEYS = [k for k, _ in HIERARCHY_LEVELS]
LEVEL_LABELS = dict(HIERARCHY_LEVELS)


def _sum_metrics(recs):
    return {
        "qty": sum(recs.mapped("qty")),
        "gross_amount": sum(recs.mapped("gross_amount")),
        "discount_amount": sum(recs.mapped("discount_amount")),
        "price_subtotal": sum(recs.mapped("price_subtotal")),
        "price_subtotal_incl": sum(recs.mapped("price_subtotal_incl")),
        "total_cost": sum(recs.mapped("total_cost")),
        "margin": sum(recs.mapped("margin")),
    }


class PosHierarchySalesReport(models.Model):
    _name = "pos.hierarchy.sales.report"
    _description = "POS Sales Report by Product Hierarchy"
    _auto = False
    _order = "date desc, id desc"

    date = fields.Datetime(string="Order Date", readonly=True)
    order_id = fields.Many2one("pos.order", string="Order", readonly=True)
    pos_reference = fields.Char(string="Receipt Number", readonly=True)
    session_id = fields.Many2one("pos.session", string="Session", readonly=True)
    config_id = fields.Many2one("pos.config", string="Point of Sale", readonly=True)
    user_id = fields.Many2one("res.users", string="Cashier", readonly=True)
    partner_id = fields.Many2one("res.partner", string="Customer", readonly=True)
    company_id = fields.Many2one("res.company", string="Company", readonly=True)
    currency_id = fields.Many2one("res.currency", string="Currency", readonly=True)
    state = fields.Selection(
        [
            ("draft", "New"),
            ("paid", "Paid"),
            ("done", "Posted"),
            ("invoiced", "Invoiced"),
        ],
        string="Status",
        readonly=True,
    )
    line_type = fields.Selection(
        [
            ("sale", "Sale"),
            ("refund", "Refund"),
        ],
        string="Type",
        readonly=True,
    )

    # 5-level Product Hierarchy
    division_id = fields.Many2one("product.division", string="Division", readonly=True)
    department_id = fields.Many2one("product.department", string="Department", readonly=True)
    custom_category_id = fields.Many2one("product.custom.category", string="Hierarchy Category", readonly=True)
    subcategory_id = fields.Many2one("product.subcategory", string="Subcategory", readonly=True)
    product_tmpl_id = fields.Many2one("product.template", string="Product Template", readonly=True)
    product_id = fields.Many2one("product.product", string="Product", readonly=True)

    # Measures
    nbr_lines = fields.Integer(string="Lines", readonly=True)
    qty = fields.Float(string="Qty Sold", readonly=True)
    average_price = fields.Monetary(string="Avg. Unit Price", currency_field="currency_id", readonly=True, aggregator="avg")
    gross_amount = fields.Monetary(string="Gross Sales", currency_field="currency_id", readonly=True)
    discount_amount = fields.Monetary(string="Discount", currency_field="currency_id", readonly=True)
    price_subtotal = fields.Monetary(string="Net Sales (Excl. Tax)", currency_field="currency_id", readonly=True)
    price_subtotal_incl = fields.Monetary(string="Total Sales", currency_field="currency_id", readonly=True)
    total_cost = fields.Monetary(string="Cost", currency_field="currency_id", readonly=True)
    margin = fields.Monetary(string="Margin", currency_field="currency_id", readonly=True)

    def _build_hierarchy_breakdown(self, start_level="division_id", include_breakdown=True, include_order_details=False):
        """Build a flattened nested breakdown tree from start_level down to Product (and optional order lines)."""
        if start_level not in LEVEL_KEYS:
            start_level = "division_id"
        start_idx = LEVEL_KEYS.index(start_level)
        active_levels = LEVEL_KEYS[start_idx:] if include_breakdown else [start_level]

        rows = []

        def walk(recs, depth):
            field_name = active_levels[depth]
            level_label = LEVEL_LABELS[field_name]
            is_last_level = depth == len(active_levels) - 1

            buckets = defaultdict(lambda: self.env["pos.hierarchy.sales.report"])
            names = {}
            for rec in recs:
                target = rec[field_name]
                key = target.id if target else 0
                buckets[key] |= rec
                if key not in names:
                    names[key] = target.display_name if target else _("Unassigned")

            # Sort siblings by Total Sales desc, keeping Unassigned at bottom
            ordered_keys = sorted(
                buckets.keys(),
                key=lambda k: (k == 0, -sum(buckets[k].mapped("price_subtotal_incl")), names[k]),
            )

            for key in ordered_keys:
                group_recs = buckets[key]
                metrics = _sum_metrics(group_recs)
                rows.append({
                    "row_kind": "leaf" if is_last_level else "group",
                    "depth": depth,
                    "indent_px": depth * 14,
                    "level_label": level_label,
                    "label": names[key],
                    **metrics,
                })
                if not is_last_level:
                    walk(group_recs, depth + 1)
                elif include_order_details:
                    for line in group_recs.sorted(key=lambda r: (r.date or fields.Datetime.now(), r.id), reverse=True):
                        rows.append({
                            "row_kind": "order_line",
                            "depth": depth + 1,
                            "indent_px": (depth + 1) * 14,
                            "level_label": _("Refund") if line.line_type == "refund" else _("Order"),
                            "label": f"{line.order_id.name or ''} ({fields.Datetime.to_string(line.date)[:10] if line.date else ''}) - {line.config_id.name or ''}",
                            "qty": line.qty,
                            "gross_amount": line.gross_amount,
                            "discount_amount": line.discount_amount,
                            "price_subtotal": line.price_subtotal,
                            "price_subtotal_incl": line.price_subtotal_incl,
                            "total_cost": line.total_cost,
                            "margin": line.margin,
                        })

        if self:
            walk(self, 0)

        return {
            "level_label": LEVEL_LABELS[start_level],
            "active_levels": [LEVEL_LABELS[k] for k in active_levels],
            "rows": rows,
            "totals": _sum_metrics(self),
            "currency": self[:1].currency_id or self.env.company.currency_id,
        }

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(
            f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                SELECT
                    l.id AS id,
                    1 AS nbr_lines,
                    s.date_order AS date,
                    s.id AS order_id,
                    s.pos_reference AS pos_reference,
                    s.session_id AS session_id,
                    ps.config_id AS config_id,
                    s.user_id AS user_id,
                    s.partner_id AS partner_id,
                    s.company_id AS company_id,
                    co.currency_id AS currency_id,
                    s.state AS state,
                    CASE WHEN l.qty < 0 THEN 'refund' ELSE 'sale' END AS line_type,
                    pt.division_id AS division_id,
                    pt.department_id AS department_id,
                    pt.custom_category_id AS custom_category_id,
                    pt.subcategory_id AS subcategory_id,
                    pp.product_tmpl_id AS product_tmpl_id,
                    l.product_id AS product_id,
                    l.qty AS qty,
                    l.price_unit / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS average_price,
                    (l.qty * l.price_unit) / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS gross_amount,
                    (l.qty * l.price_unit) * (COALESCE(l.discount, 0.0) / 100.0) / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS discount_amount,
                    l.price_subtotal / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS price_subtotal,
                    l.price_subtotal_incl / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS price_subtotal_incl,
                    COALESCE(l.total_cost, 0.0) / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS total_cost,
                    (l.price_subtotal - COALESCE(l.total_cost, 0.0)) / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS margin
                FROM pos_order_line l
                INNER JOIN pos_order s ON s.id = l.order_id
                LEFT JOIN pos_session ps ON ps.id = s.session_id
                LEFT JOIN product_product pp ON pp.id = l.product_id
                LEFT JOIN product_template pt ON pt.id = pp.product_tmpl_id
                LEFT JOIN res_company co ON co.id = s.company_id
                WHERE s.state != 'cancel'
            )
            """
        )


class PosOrderReport(models.Model):
    _inherit = "report.pos.order"

    division_id = fields.Many2one("product.division", string="Division", readonly=True)
    department_id = fields.Many2one("product.department", string="Department", readonly=True)
    custom_category_id = fields.Many2one("product.custom.category", string="Hierarchy Category", readonly=True)
    subcategory_id = fields.Many2one("product.subcategory", string="Subcategory", readonly=True)

    def _select(self):
        return (
            super()._select()
            + """,
                pt.division_id AS division_id,
                pt.department_id AS department_id,
                pt.custom_category_id AS custom_category_id,
                pt.subcategory_id AS subcategory_id
            """
        )
