# ZV Discount Engine (Odoo 18)

discount (core field) = zv_product_discount + zv_manual_discount, capped at 100.

Install: copy the folder into your addons path, update the apps list, install,
then close and reopen the POS session and hard refresh the browser.
Set "Product Discount %" on the product form.

Test in the POS (price 1000, product discount 20):
1. Add item: 800. Add again: qty 2.
2. Press %, type 10: 700, both discounts shown.
3. Add item again: new line at 800.
4. Type 95 in %: manual stops at 80.
5. Pay, check receipt, reprint, backend order, invoice and refund.

Not included: Central/Till sync, custom receipt designs, POS reports,
combo products, Sales Orders.
