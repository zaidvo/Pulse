# POS Sync: offline test report

- **Current version tested:** `pos_sync` 18.0.20.0.0, `central_to_till` 18.0.1.10.0 and `pos_cashier_restrictions` 18.0.2.0.0 (Odoo 18 Community)
- **Test dates:** 20 to 24 December 2026
- **Versions tested:** 18.0.8.0.0 (20 and 21 December), 18.0.12.0.0 (22 December), 18.0.17.0.0 (23 December), 18.0.20.0.0 (24 December)
- **Setup:** till = laptop (WSL, Docker), central = VPS. Both use the database `odoo18`.
- **Product used:** Black embroidered t-shirt, 25.00 (30.00 from 23 December)
- **Times:** UTC unless stated otherwise (local time is UTC+5)

## Summary

- **Live tests:** every opening, sale, refund, cash movement and closing reached the VPS once, in the right order. Amounts, payments, stock quantities and accounting entries matched on both sides.
- No data was lost or duplicated, and nothing went to `review` in the live tests.
- **Failure tests (isolated copy, 18.0.8.0.0):** interrupted uploads, repeated events and a killed database caused no loss or duplicates.
- **Fixed since the first report:** times, accounting date, change returned, labels, receipt numbers, and refunds made with a negative quantity.
- **Main problem left:** one event that can't sync still **blocks everything after it** (issue 9). A refund made with Odoo's own **Refund** button, or a sale with a selected customer, still causes it (issue 10).

## Retest of 18.0.20.0.0 (24 December)

Both sides were upgraded and `pos_cashier_restrictions` was activated. The register was online. Both databases were compared after each test.

| Test | Session | Action (UTC) | Result |
|---|---|---|---|
| Cash sale with customer name and phone | POS/00018 | 17:52:43, 30.00 | Passed: synced in about 30 seconds. Name and phone match |
| Cash refund with quantity -1 | POS/00018 | 17:58:12, -30.00 | Passed: synced in under a minute. The shirt went back into stock (196 to 197) |
| Closing with a sale and a cash refund | POS/00018 | 18:02:01, 100.00 | Passed: cash and accounting entry match |
| Cash sale, then card refund with quantity -1 | POS/00019 | 18:05:32 and 18:06:14 | Passed: both synced |
| Closing with a card total of -30.00 | POS/00019 | 18:07:47, 130.00 | Passed: cash entry, outgoing card payment and sales entry match |

- Receipts now start with the till code, for example `Order POS01-00035-001-0001`.
- The addons' own automated tests passed on an isolated copy: 52 for `pos_sync` and 18 for `central_to_till`.
- A refund with a negative quantity isn't linked to the original sale, so Odoo doesn't stop a refund of something never sold, or a second refund of the same item.

## Retest of 18.0.17.0.0 (23 December)

| Test | Result |
|---|---|
| Product price changed on the VPS (25.00 to 30.00) | Passed: reached the till |
| New product created on the VPS | Passed: reached the till. It needs **Point of Sale** ticked and a **POS category** to appear in the register |
| Online sale with tax and change, 87.50 (POS/00017) | Passed: tax 7.50, change 12.50 and the transfer's Scheduled Date match |
| 2 offline sales, then closing offline at 18:37:05 (11:37 PM local time), synced after midnight local time | Passed: all three accounting entries are dated 23 December on both sides. Closing cash 217.50 |

- **Limit of the accounting date test:** it synced on the next local day, but the UTC date was still 23 December. A sync several days later hasn't been repeated live.

## Retest of 18.0.12.0.0 (22 December)

One register session (POS/00016) with real offline periods. Each step was synced 2 to 7 minutes after it happened, and both databases were compared.

| Test | Action (UTC) | Reached the VPS | Result |
|---|---|---|---|
| Opening | 14:53:21, 530.00 | 15:00:09 | Passed: the VPS saved 14:53:21 |
| 4 sales: 2 card, 1 split, 1 cash with change | 15:04:20 to 15:05:21 | 15:11:08 to 15:11:12 | Passed: sale, payment and stock move times, and change (10.00), all match. See issue 12 |
| Cash Out 20 and Cash In 5 | 15:18:55 and 15:19:38 | 15:25:08 and 15:25:09 | Passed: times, amounts and labels match. See issue 13 |
| Closing | 15:30:25, 620.00 | 15:32:10 | Passed: the VPS saved 15:30:25. Cash difference 0, accounting entry 175.00 on both sides |

- Stock went from 30 to 23 on both sides. Nothing was duplicated, stuck or in `review`.
- A session with no sales (POS/00015) was closed offline at 14:52:24 and synced at 15:00:08. The VPS saved 14:52:24.
- Issues 2, 9 and 10 were not retested in this version. See the later retests and the issue table for their current status.

## Test results (18.0.8.0.0)

| # | Test | Session | Result |
|---|---|---|---|
| 1 | Open and close a register online, no sales | POS/00007 | Passed |
| 2 | Open a register offline | POS/00008 | Passed |
| 3 | Offline sales: cash, card, split payment, cash with change | POS/00008 | Passed, see issues 4, 6, 7 |
| 4 | Offline Cash In (20) and Cash Out (5) | POS/00008 | Passed, see issues 3, 5, 8 |
| 5 | Close a register offline | POS/00008 | Passed, see issues 2, 3 |
| 6 | Two full sessions offline, 12 events | POS/00009, POS/00010 | Passed |
| 7 | Upload limit of 10 events per run | POS/00009, POS/00010 | Passed: 10 events, then 2 a minute later |
| 8 | Sessions sync in order | POS/00009, POS/00010 | Passed: the first closed before the second opened |
| 9 | Restart Docker offline with 3 events waiting | POS/00011 | Passed (clean restart only) |
| 10 | Accounting, stock and cash totals | POS/00008 to POS/00010 | Passed |
| 11 | Close POS/00011 (done online) | POS/00011 | Passed |
| 30 | Restart the laptop offline with 3 events waiting | POS/00012 | Passed: nothing lost, all synced once after running the start script |

### Laptop restart (test 30)

| Time (UTC) | What happened |
|---|---|
| 17:33:01 | Register opened offline with 465.00 |
| 17:33:19 and 17:33:35 | 2 cash sales of 25.00 |
| 17:34:37 | Windows restarted, with 3 events waiting |
| 17:35:11 | Windows was back on. The POS showed an offline error, as expected before the start script is run |
| 17:36:38 | WSL started, then the database and Odoo. The start script was run around this time |
| 17:37:10 | The database and Odoo were stopped and started again. This cut off an upload attempt, with no harm |
| 17:38:12 | Odoo ready. Both sales were still listed in the POS |
| 17:39:20 | All 3 events synced after reconnecting |

- Orders, payments and stock matched on both sides, with no duplicates and nothing in `review`.
- This was a Windows restart, not a full power-off. Test 28 covers a sudden stop of the database.

### Failure tests (isolated copy)

These ran on temporary copies of both databases on the laptop, with no connection to the VPS. Sales were created by script through Odoo's own POS methods, not through the POS screen.

| # | Test | Result |
|---|---|---|
| 12 | Reply lost after the VPS saved an opening, sale, cash movement and closing | Passed: each was resent and recognised as a duplicate |
| 13 | Connection lost before the request reached the VPS | Passed: nothing saved, then sent once |
| 14 | Uploader stops before saving its progress | Passed: rerun marked all 5 events sent, nothing added on the VPS |
| 15 | Same sale sent 3 more times | Passed: ignored |
| 16 | Same sale sent 6 times at once | Passed: one sale created. The other 5 got HTTP 400, which a retry resolves |
| 17 | Same event with changed data, or same order under a new event | Passed: refused as a conflict |
| 18 | Wrong sync key | Passed: refused |
| 19 | Payments not equal to the sale total | Passed: refused, nothing saved |
| 20 | Line price or tax different on the VPS | Passed: `review`, nothing saved |
| 21 | Payment method missing on the VPS, including in a split payment | Passed: `review`, no partial save |
| 22 | Card method renamed on the VPS | Passed: matched by type |
| 23 | Product missing on the VPS | Sale correctly goes to `review`, but **blocks everything after it** (issue 9) |
| 24 | Sale with a customer | **Failed:** never sent, blocks everything after it (issue 10) |
| 25 | Refund | **Failed:** never sent, blocks everything after it (issue 10). Negative-quantity refunds work since 18.0.20.0.0 |
| 26 | Closing with a 5.00 card difference | Closing goes to `review` and **blocks the next session** (issue 9) |
| 27 | Session from 18 December synced on 20 December | Amounts match, **accounting dates are wrong** (issue 2, fixed later) |
| 28 | Database killed with 3 events waiting (like a power cut) | Passed: nothing lost, all synced |
| 29 | Manager does Cash In, then Administrator, Manager or Cashier closes | Passed for all three |

### Session figures (same on both sides)

| Session | Opening | Cash sales | Card sales | Cash In/Out | Counted cash |
|---|---|---|---|---|---|
| POS/00007 | 190.00 | 0.00 | 0.00 | 0.00 | 190.00 |
| POS/00008 | 190.00 | 110.00 | 65.00 | +15.00 | 315.00 |
| POS/00009 | 315.00 | 50.00 | 50.00 | 0.00 | 365.00 |
| POS/00010 | 365.00 | 50.00 | 50.00 | 0.00 | 415.00 |
| POS/00011 | 415.00 | 50.00 | 0.00 | 0.00 | 465.00 |
| POS/00012 | 465.00 | 50.00 | 0.00 | 0.00 | Closed later |

Stock went from 50 to 31 shirts on both sides (19 sold).

## Issues found

| # | Issue | Priority | Status in 18.0.20.0.0 |
|---|---|---|---|
| 1 | Register opening time is wrong on the VPS | High | **Fixed**, retested |
| 2 | Accounting date is wrong when a session syncs on a later day | High | **Fixed**, retested past local midnight |
| 3 | The VPS records the wrong user | High | Won't fix: only Cashier will use the register |
| 4 | Stock movement times are wrong on the VPS | Medium | **Fixed**, retested |
| 5 | Cash In/Out times are wrong on the VPS | Medium | **Fixed**, retested |
| 6 | Change returned shows as 0 on the VPS | Medium | **Fixed**, retested |
| 7 | Payment times are slightly off on the VPS | Low | **Fixed**, retested |
| 8 | Cash In/Out labels differ | Low | **Fixed**, retested |
| 9 | One event that can't sync blocks everything after it | **Critical** | **Partly fixed** (from the code): the POS now shows "Blocked", but later events still wait |
| 10 | Sales with a customer and refunds can't sync | **Critical** | **Partly fixed**: negative-quantity refunds work, retested. The Refund button and selected customers still can't sync |
| 11 | Receipt numbers can repeat after restoring the VPS database on the laptop | Low | **Fixed**: the setup scripts correct the counter, and receipts carry the till code |
| 12 | Stock transfer's Scheduled Date is wrong on the VPS | Low | **Fixed**, retested |
| 13 | The real Cash In/Out time isn't shown on any screen | Low | Open (from the code) |
| 14 | Odd characters (`Â·`) in the POS sync status | Low | Open (from the code) |
| 15 | Repeated warnings in the Odoo log | Low | Open |

Details are kept below only for issues that are still open, or that won't be fixed.

### 3. The VPS records the wrong user

- **Example:** Administrator did the cash movements and closing of POS/00008, but the VPS recorded Cashier.
- **Cause:** events don't say who did the action. The VPS uses the account that owns the sync key, which is Cashier. From the code, openings and sales are affected too.
- **Impact:** if cash goes missing, the VPS points to the wrong person.
- **Fix:** send the user's login with every event and match it to a VPS user. Save it on the session and order, and in a "Performed by" field for cash movements and closings. If no user matches, keep the login as text and don't block the sync.

### 9. One event that can't sync blocks everything after it

- **Example (18.0.8.0.0):** one sale used a product missing on the VPS. The next sale in that session synced, but the closing and the whole next session stayed `pending`.
- **Cause:** a closing waits until every sale in its session is `sent`, and a new session can't open on the VPS until the previous one closes. A closing with a card difference goes to `review` and has the same effect.
- **What is better now (from the code):** sales the VPS rejected are retried, and the POS sync label shows **Blocked** with a reason. Unsupported sales are not retried.
- **Impact:** the shop keeps selling, but the VPS falls further behind until someone fixes the blocked event.
- **Fix:**
  - Add a manager screen listing `review` events with the reason and a **Retry** button.
  - Decide how later sessions can continue when one sale needs attention.

### 10. The Refund button and selected customers can't sync

- **Works now:** refunds made by adding the item to a new order with a negative quantity, paid by cash or card.
- **Still can't sync:** a refund made with the **Refund** button in the Orders screen, and a sale with a selected customer.
- **Cause:** `_sync_unsupported` in `pos_sync/bridge.py` sends orders with `refunded_orderline_id` or `partner_id` to `review`.
- **Impact:** each one triggers issue 9. `pos_cashier_restrictions` hides the Customer button on tills, but not the Refund button.
- **Fix:** support linked refunds, or hide the Refund button on tills.
- **Workaround:** use a negative quantity, and never the Refund button.

### 13. The real Cash In/Out time isn't shown on any screen

- **Example:** a Cash Out made at 15:18:55 synced at 15:25:08. The VPS saved the right time in the new field `pos_sync_moved_at` ("Original POS Cash Time"), but no screen shows it. The record's own creation time is still 15:25:08.
- **Cause:** the field was added in `pos_sync/cash.py`, but the addon has no view for it.
- **Impact:** small. The time, date and amount are stored correctly, but a manager can't see when the cash moved.
- **Fix:** add the field to the bank/cash transaction list and form on the VPS.

### 14. Odd characters in the POS sync status

- **Cause:** the `·` separator in `pos_sync/monitor.py` (lines 104 and 110) was saved with the wrong encoding, so it will show as `Â·`.
- **Impact:** display only.
- **Fix:** replace it with a real `·` and save the file as UTF-8.

### 15. Repeated warnings in the Odoo log

- **Recycle Bin (`zehntech_recycle_bin`):** its `create` method uses the old style without `@api.model_create_multi`. This prints a long warning every time Odoo starts, including each minute when the product download runs. It fills the log and can hide real errors.
- **POS Sync:** `pos.sync.stage` and `pos.sync.activity` have no access rules. This prints a warning on install and upgrade only.
- **Impact:** neither affects sales or syncing.
- **Fix:** update `create` to the batch style, and add an `ir.model.access.csv` for both models.

## Risks seen in the code (not tested)

- Sales with an invoice, fiscal position, lot or serial number, or combo also go to `review`, so they should cause issue 9 too.
- If the accounting period is already locked when a late closing syncs, the result is unknown.

## Setup notes

- **After a PC restart, run the start script manually:** this is by design, to keep the setup simple. The POS shows an offline error and nothing syncs until it's run. Sales already made are safe.
- **Upload job off after a restore:** restoring the VPS backup on the laptop neutralizes the database, which turns off `POS Sync - Upload paid sales`. Run the sync setup script after every restore and check that the job is active.
- **Close and sync the register before a backup:** an open session has a different shift ID on each side. From the code, restoring in that state would stop new sales from syncing.
- **Cash In/Out is hidden for Cashier:** the button needs Invoicing/Billing permission. Manager and Administrator have it.
- **"Reload site?" after closing offline is normal:** Odoo shows it when the browser is offline. Click **Reload**.

- **Refresh the POS page if the internet drops while it's open:** the browser tells the page it's offline, and Odoo's POS then stops contacting the server, even the one on the same laptop. Opening the register fails with "The register cannot be opened while offline". Pressing F5 fixes it. This is standard Odoo behaviour, not an addon bug. The addon could avoid it by ignoring the browser's offline signal on a local till.

- **New addons must be activated on each side:** `Install.bat` upgrades installed addons but doesn't activate new ones. A restored VPS backup already has them active.
- **Sync interval:** set `SALES_SYNC_MINUTES` and `CATALOG_SYNC_MINUTES` (1 to 4) in `settings.env`, then run `Sync.bat`.

## Releasing updates

1. Close the register and check that nothing is waiting to sync.
2. Back up the VPS database.
3. Upgrade the **VPS first**, then the till. A newer till waits until the VPS supports its features.
4. Keep accepting the old event format, so events already waiting can still sync.

## Manual corrections made on the VPS

These fixed the stored values of sessions synced with 18.0.8.0.0.

| Records | What was corrected |
|---|---|
| POS/00007 | Opening and closing times |
| POS/00008 | Opening and closing times, sale payment times, stock times, change returned |

**Not corrected:**
- POS/00008: cash movement times, user and labels
- POS/00009, POS/00010 and POS/00011: opening, closing, stock and payment times
- POS/00012: opening, stock and payment times
- Sessions from 19 December: their original opening times are no longer available

Undo scripts are in the `vps-corrections` folder next to `Pulse`.

## Suggested fix order

1. Issue 10: hide or support the Refund button on tills
2. Issue 9: a way to retry or skip a blocked event
3. Issue 15: the log warnings
4. Issues 13 and 14

## Still not tested

- Sales with an invoice, lot or serial number, or combo
- A closing synced several days late, or into a locked accounting period
- Cash In/Out synced on a later day
- Refunds made offline
- Order discounts (Odoo's Global Discounts feature is off)
- More than one till syncing to the same VPS
- Issue 9 on versions after 18.0.8.0.0
