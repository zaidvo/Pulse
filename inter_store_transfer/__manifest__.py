{
    'name': 'Inter-Store Transfer On Cloud',
    'version': '18.0.1.0.0',
    'category': 'Inventory/Inventory',
    'summary': 'Simple inter-store goods transfer form backed by native Odoo stock pickings and moves',
    'description': """
Inter-Store Transfer On Cloud
=============================
Provides a clean, easy-to-use form to transfer goods from one store/warehouse to another
while generating and validating native Odoo stock.picking and stock.move records behind the scenes.

Features:
- Simple 2-step flow (Draft -> Dispatch to Transit -> Confirm Receipt) or 1-step direct transfer.
- Quick barcode / SKU scanner field to add or increment products.
- Live On-Hand stock display at the source store.
- Shortage/variance tracking on receipt and safe Cancel & Return for in-transit transfers.
- Printable Transfer Slip / Gate Pass (PDF) with signature blocks.
- Smart button linking directly to the underlying Odoo Stock Transfers.
    """,
    'author': 'Zaid Vohra',
    'license': 'LGPL-3',
    'depends': ['stock', 'mail'],
    'data': [
        'security/inter_store_transfer_security.xml',
        'security/ir.model.access.csv',
        'data/ir_sequence_data.xml',
        'report/inter_store_transfer_report.xml',
        'views/inter_store_transfer_views.xml',
    ],
    'installable': True,
    'application': True,
}
