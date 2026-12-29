from odoo import models


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    def _render_qweb_pdf_prepare_streams(self, report_ref, data, res_ids=None):
        if data and data.get('label_width_mm') and data.get('label_height_mm'):
            self = self.with_context(
                apparel_label_width_mm=float(data['label_width_mm']),
                apparel_label_height_mm=float(data['label_height_mm']),
            )
        return super()._render_qweb_pdf_prepare_streams(report_ref, data, res_ids=res_ids)

    def _build_wkhtmltopdf_args(
        self,
        paperformat_id,
        landscape,
        specific_paperformat_args=None,
        set_viewport_size=False,
    ):
        command_args = super()._build_wkhtmltopdf_args(
            paperformat_id,
            landscape,
            specific_paperformat_args=specific_paperformat_args,
            set_viewport_size=set_viewport_size,
        )
        width_mm = self.env.context.get('apparel_label_width_mm')
        height_mm = self.env.context.get('apparel_label_height_mm')
        if width_mm and height_mm:
            skip_flags = {'--page-size', '--page-width', '--page-height', '--orientation'}
            filtered = []
            idx = 0
            while idx < len(command_args):
                if command_args[idx] in skip_flags:
                    idx += 2
                else:
                    filtered.append(command_args[idx])
                    idx += 1
            filtered.extend([
                '--page-width', f'{width_mm:.2f}mm',
                '--page-height', f'{height_mm:.2f}mm',
                '--orientation', 'Portrait',
            ])
            return filtered
        return command_args
