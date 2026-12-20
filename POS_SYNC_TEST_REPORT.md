# POS Sync: offline test report

- **Addon:** `pos_sync` 18.0.8.0.0 (Odoo 18 Community)
- **Test date:** 20 December 2026
- **Setup:** till = laptop (WSL, Docker), central = VPS. Both use the database `odoo18`.
- **Product used:** Black embroidered t-shirt, 25.00
- **Times:** UTC unless stated otherwise (local time is UTC+5)

## Summary

- **Live tests:** every offline opening, sale, cash movement and closing reached the VPS once, in the right order.
- Amounts, payments, stock quantities and accounting entries matched on both sides.
- No data was lost or duplicated, and nothing went to `review` in the live tests.
- **Failure tests (isolated copy):** interrupted uploads, repeated events and a killed database caused no loss or duplicates.
- **Main problem:** one sale that can't sync **blocks its session's closing and every later session**. Selecting a customer or making a refund is enough to cause it (issues 9 and 10).
- The VPS also stores **wrong times**, the **wrong accounting date** after a late sync, and the **wrong user**.

## Test results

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
| 25 | Refund | **Failed:** never sent, blocks everything after it (issue 10) |
| 26 | Closing with a 5.00 card difference | Closing goes to `review` and **blocks the next session** (issue 9) |
| 27 | Session from 18 December synced on 20 December | Amounts match, **accounting dates are wrong** (issue 2) |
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
| POS/00012 | 465.00 | 50.00 | 0.00 | 0.00 | Still open at the last check |

Stock went from 50 to 31 shirts on both sides (19 sold).

## Issues found

| # | Issue | Priority | Needs a laptop change? |
|---|---|---|---|
| 1 | Register opening time is wrong on the VPS | High | Yes |
| 2 | Register closing time is wrong on the VPS | High | No |
| 3 | The VPS records the wrong user | High | Yes |
| 4 | Stock movement times are wrong on the VPS | Medium | No |
| 5 | Cash In/Out times are wrong on the VPS | Medium | No |
| 6 | Change returned shows as 0 on the VPS | Medium | No |
| 7 | Payment times are slightly off on the VPS | Low | Yes |
| 8 | Cash In/Out labels differ | Low | Yes |
| 9 | One event that can't sync blocks everything after it | **Critical** | Yes |
| 10 | Sales with a customer and refunds can't sync | **Critical** | Yes |

### 1. Register opening time is wrong on the VPS

- **Example:** POS/00008 opened at 15:16:12, but the VPS saved 15:26:04. Its sales appeared to happen before the register opened.
- **Cause:** the laptop doesn't send the opening time, so Odoo on the VPS uses its current time. See `_set_opening_control_data` and `_receive_opening` in `pos_sync/bridge.py`.
- **Impact:** shift reports are wrong, and the gap grows with the time spent offline.
- **Fix:** send the opening time and set `start_at` from it after `set_opening_control()`.

### 2. Register closing time is wrong on the VPS

- **Example:** POS/00008 closed at 15:42:16, but the VPS saved 15:48:10.
- **Cause:** the laptop sends `closed_at`, but `receive_close` in `pos_sync/closing.py` doesn't use it.
- **Impact:** shift reports are wrong. **Accounting dates are wrong too (confirmed):** a session closed on 18 December and synced on 20 December was posted on 18 December on the laptop and 20 December on the VPS. At month end, this puts sales in the wrong month.
- **Fix:** set `stop_at` from `closed_at` after `update_closing_control_state_session()` and before `close_session_from_ui()`. Handle the accounting date separately, including locked periods.

### 3. The VPS records the wrong user

- **Example:** Administrator did the cash movements and closing of POS/00008, but the VPS recorded Cashier.
- **Cause:** events don't say who did the action. The VPS uses the account that owns the sync key, which is Cashier. From the code, openings and sales are affected too.
- **Impact:** if cash goes missing, the VPS points to the wrong person.
- **Fix:** send the user's login with every event and match it to a VPS user. Save it on the session and order, and in a "Performed by" field for cash movements and closings. If no user matches, keep the login as text and don't block the sync.

### 4. Stock movement times are wrong on the VPS

- **Example:** a sale at 15:17 shows its stock movement at 15:26.
- **Cause:** Odoo stamps stock moves with the current time, and `post_sale` in `pos_sync/posting.py` doesn't correct it.
- **Impact:** quantities are right, but stock history is wrong.
- **Fix:** after posting the sale, set the dates on the transfer, stock moves and move lines from `sold_utc`.

### 5. Cash In/Out times are wrong on the VPS

- **Example:** movements made at 15:40 show as 15:48.
- **Cause:** the laptop sends `moved_at`, but `receive_cash` in `pos_sync/cash.py` doesn't use it.
- **Impact:** you can't tell when cash left the drawer. After midnight, the date would be wrong too.
- **Fix:** set the statement line's date from `moved_at` in the company's timezone. Store the exact time in a new field and leave `create_date` alone.

### 6. Change returned shows as 0 on the VPS

- **Example:** a customer owed 75, paid 85 and got 10 back. "Returned" is 10 on the laptop and 0 on the VPS.
- **Cause:** `post_sale` in `pos_sync/posting.py` always passes `amount_return=0`.
- **Impact:** cash totals are right, but reports that read this field are wrong, including the ongoing session report in `advanced_pos_reports`.
- **Fix:** set `amount_return` **after** the order is created. Passing it into `_process_order` would make Odoo add a second change payment.

### 7. Payment times are slightly off on the VPS

- **Example:** up to 19 seconds different.
- **Cause:** the laptop doesn't send each payment's time, so the VPS uses the order time.
- **Fix:** send `payment_date` with each payment.

### 8. Cash In/Out labels differ

- **Example:** `POS/00008-in-test in` on the laptop, `POS/00008-Cash In-test in` on the VPS.
- **Impact:** cosmetic. The reason ("test in") and the amount are stored correctly on both sides.
- **Fix:** set the same label in the laptop's `try_cash_in_out` override.

### 9. One event that can't sync blocks everything after it

- **Example:** one sale used a product missing on the VPS. The next sale in that session synced, but the closing and the whole next session stayed `pending`.
- **Cause:** a closing waits until every sale in its session is `sent`, and a new session can't open on the VPS until the previous one closes. A closing with a card difference goes to `review` and has the same effect.
- **No automatic recovery:** events in `review` are never retried. Adding the product back didn't help. Everything synced only after the sale was manually set back to `pending`.
- **Impact:** the shop keeps selling normally while the VPS silently falls further behind.
- **Fix:**
  - Add a screen listing `review` events with the reason and a **Retry** button.
  - Warn the user when an event is in `review` or has been waiting too long.
  - Decide how later sessions can continue when one sale needs attention.

### 10. Sales with a customer and refunds can't sync

- **Example:** a sale with a customer selected, and a refund, both went to `review` on the laptop as "Unsupported sale" and were never sent.
- **Cause:** `_queue_sale` in `pos_sync/bridge.py` sends sales with a customer to `review`, and `validate` in `pos_sync/protocol.py` rejects negative quantities and totals.
- **Impact:** both are everyday actions, and each one triggers issue 9.
- **Fix:** support both. Until then, stop cashiers from doing them at a synced register.
- **Workaround:** don't select a customer or make refunds at this register.

## Risks seen in the code (not tested)

- Sales with an invoice, fiscal position, lot or serial number, or combo also go to `review`, so they should cause issue 9 too.
- If the accounting period is already locked when a late closing syncs, the result is unknown.

## Setup notes

- **After a PC restart, run the start script manually:** this is by design, to keep the setup simple. The POS shows an offline error and nothing syncs until it's run. Sales already made are safe.
- **Upload job off after a restore:** restoring the VPS backup on the laptop neutralizes the database, which turns off `POS Sync - Upload paid sales`. Run the sync setup script after every restore and check that the job is active.
- **Close and sync the register before a backup:** an open session has a different shift ID on each side. From the code, restoring in that state would stop new sales from syncing.
- **Cash In/Out is hidden for Cashier:** the button needs Invoicing/Billing permission. Manager and Administrator have it.
- **"Reload site?" after closing offline is normal:** Odoo shows it when the browser is offline. Click **Reload**.

## Releasing the fixes

1. Upgrade the **VPS first**, then the laptop. The current VPS version rejects fields it doesn't know.
2. Keep accepting the old event format, so events already waiting can still sync.
3. Add tests for a late sync, a sync after midnight, and a user who isn't the sync account.

## Manual corrections made on the VPS

These fixed the stored values only. The addon still has the issues.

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

1. Issues 9 and 10: they can stop syncing completely
2. Issue 2, including the accounting date
3. Issues 1 and 3
4. Issues 4, 5 and 6
5. Issues 7 and 8

## Still not tested

- Sales with an invoice, lot or serial number, or combo
- A late closing into a locked accounting period
- Cash In/Out synced on a later day
- More than one till syncing to the same VPS
- The fixes themselves: rerun the tests above after each release
