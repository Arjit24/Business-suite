# Fixes from the 0.5.0 review

Plan written and built 2026-12-26. Each part has tests. Migrations run on SQLite and Postgres.

| # | Problem in 0.5.0 | Fix |
|---|---|---|
| 1 | Django 5.2.19 has 7 known vulnerabilities | Django 5.2.20 in the app and the accounts server |
| 2 | Invoicing an order, then fulfilling it, takes the stock out twice (also an order and an invoice from one quote) | Goods leave once per sale |
| 3 | A purchase order can be billed once, so a second delivery can't be | Bill what has arrived and isn't billed yet, as often as needed |
| 4 | Taxes apply to the whole document, so mixed rates are wrong | Tax per line |
| 5 | No way to credit or refund a paid invoice | Credit notes with refunds and returned stock |
| 6 | Deleting a draft invoice leaves a gap in the numbers | Invoices and credit notes get their number when issued |
| 7 | Profit takes off everything bought, not the cost of what was sold | Cost of goods sold |
| 8 | Products are a plain dropdown; totals need a button | Product search and live totals |
| 9 | Nobody is told about a new version | An update notice in the desktop app |
| 10 | GST rates are out of date | 0, 5, 18 and 40% |
| 11 | Setup needs an online account | The Orvel account is optional |
| 12 | "Open source" while the repository is private; the offline limit isn't mentioned | Correct the wording |
| 13 | ₹335,087, a stray scrollbar on tabs, a wrapped minus sign | Small fixes |
| 14 | The default tax isn't ticked on a new document, so it goes out without tax (found while checking the fixes) | It's ticked |

## Decisions (Orders)

- **Goods leave once per sale.** Before an order or invoice moves stock, it looks at the rest of its sale (its source, what was made from it, and what else was made from the same quote). A quote that already has an order is invoiced from that order.
- **`DocumentLine.from_line`** is the id of the line a line was copied from (a plain UUID, no foreign key: purchase order lines are replaced on editing, and issued lines never change). Billed and credited amounts are added up from it. A purchase order with a bill can't be edited until the bill is voided or deleted.
- **`DocumentLine.taxes`** is a JSON list of `{"name", "rate", "tax_rate"}`: the taxes on that line as they were when chosen, before a plugin splits them. `DocumentTax` stays the document's summary and gains `base`, the amount it was worked out on. The hook `orders.document_taxes` gets each tax with its base.
- **Which tax a line gets:** the one chosen on the line, else the product's usual tax (`orders.ProductTax`, set on the product page), else the taxes ticked on the document.
- **Credit notes** (`Kind.CREDIT_NOTE`, `CN-0001`) are made from an issued invoice, for all or part of it. Issuing one lowers what the customer owes (`amount_credited` on the invoice) and leaves the rest to refund; refunds are payments on the credit note. "The goods came back" puts them in stock. Reports and the dashboard take credit notes off sales.
- **Numbers:** an invoice or credit note has no number while it is a draft. Drafts from before keep theirs.
- **Cost of goods sold:** issuing an invoice or bill stores `unit_cost` on lines whose product is kept in stock. Profit = sales − cost of goods sold − bills for anything not kept in stock − expenses. Documents from before use the product's cost price now.
- **Two taxes ticked on the document both apply to every line** (some countries add one tax to another). For goods at different rates, set the tax on the product or the line.
- **A bill made on its own** (not from the purchase order) counts as a separate purchase and adds stock. "Make bill" on the order doesn't.
- **Upgrading:** each old line gets its document's taxes, so totals, numbers and stock stay as they were.
- The Postgres rules (`orders` 0004) are replaced to cover credit notes and `amount_credited`.

## Left for the owner

- Publish the website and the accounts server so the Django update and `version.json` go live.
- Decide whether the repository becomes public.
- Release the version: `suite.__version__` still says 0.5.0, and the packaged Mac and Windows apps haven't been built with these changes.
- Take new website screenshots: the editor, reports and sample data look different.
- Pillow 13.0.0 has a known vulnerability (CVE-2026-137940) with no fixed release listed yet.
- Ask an accountant to check the GST rates and the credit note wording before a real shop relies on them.
- Linking an existing install to an Orvel account later (Phase 8 step 6) is still not built.
