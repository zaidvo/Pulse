from datetime import datetime, time

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..report.pos_hierarchy_sales_report import LEVEL_KEYS, LEVEL_LABELS


class PosHierarchySalesWizard(models.TransientModel):
    _name = "pos.hierarchy.sales.wizard"
    _description = "POS Sales by Product Hierarchy Filter"

    date_from = fields.Date(string="Date From")
    date_to = fields.Date(string="Date To")
    division_id = fields.Many2one("product.division", string="Division")
    department_id = fields.Many2one(
        "product.department",
        string="Department",
        domain="[('division_id', '=', division_id)] if division_id else []",
    )
    custom_category_id = fields.Many2one(
        "product.custom.category",
        string="Hierarchy Category",
        domain="[('department_id', '=', department_id)] if department_id else ([('division_id', '=', division_id)] if division_id else [])",
    )
    subcategory_id = fields.Many2one(
        "product.subcategory",
        string="Subcategory",
        domain="[('category_id', '=', custom_category_id)] if custom_category_id else ([('department_id', '=', department_id)] if department_id else ([('division_id', '=', division_id)] if division_id else []))",
    )
    config_ids = fields.Many2many("pos.config", string="Point of Sale")
    line_type = fields.Selection(
        [
            ("all", "Sales & Refunds"),
            ("sale", "Sales Only"),
            ("refund", "Refunds Only"),
        ],
        string="Transaction Type",
        default="all",
        required=True,
    )
    group_by_level = fields.Selection(
        [
            ("division_id", "Division"),
            ("department_id", "Department"),
            ("custom_category_id", "Hierarchy Category"),
            ("subcategory_id", "Subcategory"),
            ("product_id", "Product"),
        ],
        string="Start Level",
        default="division_id",
        required=True,
    )
    include_breakdown = fields.Boolean(
        string="Include Full Hierarchy Breakdown",
        default=True,
        help="Show nested subtotals down through Department, Category, Subcategory, and Product.",
    )
    include_order_details = fields.Boolean(
        string="Include Order Lines (PDF)",
        default=False,
        help="Also list individual POS orders under each product in the PDF.",
    )

    @api.onchange("division_id")
    def _onchange_division_id(self):
        if self.department_id and self.department_id.division_id != self.division_id:
            self.department_id = False
            self.custom_category_id = False
            self.subcategory_id = False

    @api.onchange("department_id")
    def _onchange_department_id(self):
        if self.custom_category_id and self.custom_category_id.department_id != self.department_id:
            self.custom_category_id = False
            self.subcategory_id = False

    @api.onchange("custom_category_id")
    def _onchange_custom_category_id(self):
        if self.subcategory_id and self.subcategory_id.category_id != self.custom_category_id:
            self.subcategory_id = False

    def _build_domain(self):
        self.ensure_one()
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise UserError(_("Date From cannot be after Date To."))
        domain = []
        if self.date_from:
            domain.append(("date", ">=", fields.Datetime.to_string(datetime.combine(self.date_from, time.min))))
        if self.date_to:
            domain.append(("date", "<=", fields.Datetime.to_string(datetime.combine(self.date_to, time.max))))
        if self.division_id:
            domain.append(("division_id", "=", self.division_id.id))
        if self.department_id:
            domain.append(("department_id", "=", self.department_id.id))
        if self.custom_category_id:
            domain.append(("custom_category_id", "=", self.custom_category_id.id))
        if self.subcategory_id:
            domain.append(("subcategory_id", "=", self.subcategory_id.id))
        if self.config_ids:
            domain.append(("config_id", "in", self.config_ids.ids))
        if self.line_type != "all":
            domain.append(("line_type", "=", self.line_type))
        return domain

    def action_view_report(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "pos_hierarchy_sales_report.action_pos_hierarchy_sales_report"
        )
        start_idx = LEVEL_KEYS.index(self.group_by_level)
        group_fields = LEVEL_KEYS[start_idx:] if self.include_breakdown else [self.group_by_level]
        action["name"] = _("POS Sales by %s", LEVEL_LABELS[self.group_by_level])
        action["domain"] = self._build_domain()
        action["context"] = {
            "group_by": group_fields,
            "pivot_row_groupby": group_fields,
        }
        return action

    def _get_pdf_breakdown(self):
        self.ensure_one()
        records = self.env["pos.hierarchy.sales.report"].search(self._build_domain())
        return records._build_hierarchy_breakdown(
            start_level=self.group_by_level,
            include_breakdown=self.include_breakdown,
            include_order_details=self.include_order_details,
        )

    def action_print_pdf(self):
        self.ensure_one()
        self._build_domain()
        return self.env.ref("pos_hierarchy_sales_report.action_report_pos_hierarchy_sales_pdf").report_action(self)
