from odoo import fields, models, tools


class ZvPosDiscountReport(models.Model):
    _name = "zv.pos.discount.report"
    _description = "POS Orders Discount Report"
    _auto = False
    _order = "date desc, id desc"

    date = fields.Datetime(string="Order Date", readonly=True)
    order_id = fields.Many2one("pos.order", string="Order", readonly=True)
    pos_reference = fields.Char(string="Receipt Number", readonly=True)
    session_id = fields.Many2one("pos.session", string="Session", readonly=True)
    config_id = fields.Many2one("pos.config", string="Point of Sale", readonly=True)
    user_id = fields.Many2one("res.users", string="Cashier", readonly=True)
    partner_id = fields.Many2one("res.partner", string="Customer", readonly=True)
    product_id = fields.Many2one("product.product", string="Product", readonly=True)
    product_categ_id = fields.Many2one("product.category", string="Product Category", readonly=True)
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

    qty = fields.Float(string="Qty", readonly=True)
    price_unit = fields.Monetary(string="Unit Price", currency_field="currency_id", readonly=True, aggregator="avg")
    price_before_discount = fields.Monetary(string="Original Amount", currency_field="currency_id", readonly=True)
    zv_product_discount = fields.Float(string="Product Disc.%", digits="Discount", readonly=True, aggregator="avg")
    zv_manual_discount = fields.Float(string="Manual Disc.%", digits="Discount", readonly=True, aggregator="avg")
    discount = fields.Float(string="Total Disc.%", digits="Discount", readonly=True, aggregator="avg")
    product_discount_amount = fields.Monetary(string="Product Discount", currency_field="currency_id", readonly=True)
    manual_discount_amount = fields.Monetary(string="Manual Discount", currency_field="currency_id", readonly=True)
    other_discount_amount = fields.Monetary(string="Other Discount", currency_field="currency_id", readonly=True)
    total_discount_amount = fields.Monetary(string="Total Discount", currency_field="currency_id", readonly=True)
    price_subtotal = fields.Monetary(string="Net Untaxed", currency_field="currency_id", readonly=True)
    price_subtotal_incl = fields.Monetary(string="Final Total", currency_field="currency_id", readonly=True)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(
            f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                SELECT
                    l.id AS id,
                    s.date_order AS date,
                    s.id AS order_id,
                    s.pos_reference AS pos_reference,
                    s.session_id AS session_id,
                    ps.config_id AS config_id,
                    s.user_id AS user_id,
                    s.partner_id AS partner_id,
                    l.product_id AS product_id,
                    pt.categ_id AS product_categ_id,
                    s.company_id AS company_id,
                    c.currency_id AS currency_id,
                    s.state AS state,
                    CASE WHEN l.qty < 0 THEN 'refund' ELSE 'sale' END AS line_type,
                    l.qty AS qty,
                    l.price_unit / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS price_unit,
                    (l.qty * l.price_unit) / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS price_before_discount,
                    COALESCE(l.zv_product_discount, 0.0) AS zv_product_discount,
                    COALESCE(l.zv_manual_discount, 0.0) AS zv_manual_discount,
                    COALESCE(l.discount, 0.0) AS discount,
                    CASE
                        WHEN COALESCE(l.discount, 0.0) > 0
                             AND ABS((COALESCE(l.zv_product_discount, 0.0) + COALESCE(l.zv_manual_discount, 0.0)) - COALESCE(l.discount, 0.0)) < 0.01
                        THEN (l.qty * l.price_unit) * (COALESCE(l.zv_product_discount, 0.0) / 100.0) / COALESCE(NULLIF(s.currency_rate, 0), 1.0)
                        ELSE 0.0
                    END AS product_discount_amount,
                    CASE
                        WHEN COALESCE(l.discount, 0.0) > 0
                             AND ABS((COALESCE(l.zv_product_discount, 0.0) + COALESCE(l.zv_manual_discount, 0.0)) - COALESCE(l.discount, 0.0)) < 0.01
                        THEN (l.qty * l.price_unit) * (COALESCE(l.zv_manual_discount, 0.0) / 100.0) / COALESCE(NULLIF(s.currency_rate, 0), 1.0)
                        ELSE 0.0
                    END AS manual_discount_amount,
                    CASE
                        WHEN COALESCE(l.discount, 0.0) > 0
                             AND ABS((COALESCE(l.zv_product_discount, 0.0) + COALESCE(l.zv_manual_discount, 0.0)) - COALESCE(l.discount, 0.0)) >= 0.01
                        THEN (l.qty * l.price_unit) * (COALESCE(l.discount, 0.0) / 100.0) / COALESCE(NULLIF(s.currency_rate, 0), 1.0)
                        ELSE 0.0
                    END AS other_discount_amount,
                    (l.qty * l.price_unit) * (COALESCE(l.discount, 0.0) / 100.0) / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS total_discount_amount,
                    l.price_subtotal / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS price_subtotal,
                    l.price_subtotal_incl / COALESCE(NULLIF(s.currency_rate, 0), 1.0) AS price_subtotal_incl
                FROM pos_order_line l
                INNER JOIN pos_order s ON s.id = l.order_id
                LEFT JOIN pos_session ps ON ps.id = s.session_id
                LEFT JOIN product_product pp ON pp.id = l.product_id
                LEFT JOIN product_template pt ON pt.id = pp.product_tmpl_id
                LEFT JOIN res_company c ON c.id = s.company_id
                WHERE s.state != 'cancel'
            )
            """
        )
