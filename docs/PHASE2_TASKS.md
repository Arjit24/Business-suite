# Phases 1–3: Orders, Inventory, CRM and the desktop download

Status: **built** (2026-11-26). All nine steps below are done, with tests; the desktop builds for macOS and Windows run in CI. The owner asked for Orders and Inventory built from Orvin, then CRM, then the downloadable app, one after the other. This file records how Orvin maps onto the suite and the order of the work.

## What comes from Orvin, and how it changes

Orvin (`/Volumes/MyDrive/RetailManagement`) is read for ideas and logic. Nothing is copied from its settings or anything with credentials.

| Orvin | Business Suite | Why it changed |
|---|---|---|
| `Product` (EDP, AltrEDP, Category, Name, ShortDsc, ListPrice, MinOrderQty, image) | `inventory.Product` (sku, alt_code, category, name, description, unit, sale_price, cost_price, min_order_qty, reorder_level, image) | Plain field names, decimal quantities, plus cost price and reorder level for low-stock alerts |
| `StockLocation` (with a default, created on first use) | `inventory.StockLocation` | Same idea |
| `Inventory` + `InventoryStock` (a total plus per-location quantities) | `inventory.StockLevel` per product and location, plus `inventory.StockMovement` | Each change is a movement row (received, sold, adjusted, moved), so stock has a history |
| `Customer`, `Vendor` | `contacts.Contact` with the customer or vendor flag | Contacts are shared by every module. GSTIN and PAN aren't carried over (country-specific; plugin later) |
| `Quotations`, `PurchaseOrder`, `PurchaseInvoice`, `SalesInvoice` and four item tables | `orders.Document` (kind: quote, sales order, invoice, purchase order, bill) with `orders.DocumentLine` | One model, one set of screens. Quote → order → invoice, and purchase order → bill, are conversions between kinds |
| IDs from a truncated MD5 of the UUID | `orders.NumberSequence` per kind (`Q-0001`, `INV-0001`, …), editable prefix and next number | Readable, sequential, no clashes |
| `TaxRule` + `DocumentTax` (snapshot of name and rate) | `orders.TaxRate` + `orders.DocumentTax` | Same: generic named rates, snapshotted onto each document. HSN codes aren't carried over |
| Sales invoice deducts stock and refuses shortages | Issuing an invoice (or fulfilling an order) takes stock out, refusing shortages | Same rule, done through `inventory.services` |
| Purchase invoices matched to PO lines; stock received once complete | "Receive" on a purchase order records received quantities per line (partial receipts) | Receipt is explicit, and partial receipts move stock straight away |
| `csv_import.py` (columns by position) | `core.imports`: CSV or Excel, columns by header name, all rows checked before anything is saved | Safer import, with a template file to download |
| `desktop/launcher.py`, `single_instance.py`, `retail.spec`, Windows build workflow | `desktop/` launcher, one copy per data folder, PyInstaller spec, macOS and Windows builds in CI | Adapted to the suite's settings and data folder |
| `business/backup.py` | `core.backup`: download a full backup, restore from one, automatic copy before updates, export everything as CSV | Also works on Postgres (JSON dump) |
| Licensing, tenants, hosted site | Not carried over | Open source, one business per install |

## Rules kept

- Orders works with or without Inventory. A line can name a product; stock moves only when Inventory is on. Orders reaches Inventory only through `modules.inventory.services`, and stores the product's id and a snapshot (SKU, name), not a foreign key to Inventory's models.
- CRM reaches Orders (won deal → quote) only through `modules.orders.services`, and only when Orders is on.
- Every model is `Audited`, with UUID keys and timestamps. Stock movements and payments are the record of what happened.

## Steps

1. Inventory: products, locations, stock levels and movements, adjust and move stock, low-stock list
2. Orders: tax rates, number sequences, documents and lines, totals
3. Orders: the flow (send, accept, convert, issue, fulfil, receive, void), stock effects, payments
4. Printable PDF documents
5. Import from CSV or Excel: products, contacts, opening stock
6. CRM: stages, deals, pipeline board, activities and follow-ups, won deal → quote
7. Backup and restore, export everything
8. Desktop app: launcher, one copy at a time, data-folder choice on first start, PyInstaller builds for macOS and Windows in CI
9. Docker image and compose file

## Left for later

- **Signing.** The apps aren't signed yet, so macOS and Windows warn on first open (the README explains how to open them). Signing needs an Apple Developer account and a Windows signing certificate (plan §4).
- **Linux desktop app** (AppImage/Flatpak). Linux servers use Docker.
- **Backups to the cloud** (rclone, S3). Backups are local files for now; copy them off the computer.
- ~~**Fonts beyond Western European** in PDFs~~: done in Phase 5 (Noto Sans embedded, with HarfBuzz shaping for the main Indian scripts).
- **Email reminders** for CRM follow-ups need email settings; follow-ups show on the dashboard and the Follow-ups page.
- **Product pictures** are kept in the data folder; they aren't shown on PDFs.
