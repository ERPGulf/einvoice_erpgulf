# Wafeq (Wafeq FZ-LLC, UAE)

Code: `countries/ae/providers/wafeq/`. API: https://docs.wafeq.com/uae-einvoicing

## Set up

1. Install or update this app and run `bench --site <site> migrate`.
2. Create an **E-Invoice Provider Settings** row:
   - Provider `Wafeq FZ-LLC`, Auth Type `api_key`
   - Environment `Sandbox` or `Production`. It must match the key (`pk_test_` or `pk_live_`).
   - Participant ID `0235:` and the company's 10-digit TIN
   - Base URL `https://api.wafeq.com/ae/v1` for both environments
   - API Key
3. Save, then press **Verify Token**.
4. In Wafeq, under Developer > Webhooks, add the Webhook URL shown on the row, with all
   `document.*` events. Paste the signing secret into **Webhook Secret**.
5. On the Company, choose the provider. Saving an enabled row switches e-invoicing on for the
   company, so keep the row disabled until you are ready.

## What it does

| When | What happens |
| --- | --- |
| Sales Invoice is submitted | Wafeq checks it first. If it would be refused, it stays a draft and shows why. |
| It passes | It is sent once. A repeat after a lost answer cannot create a second one. |
| Wafeq or the FTA answers | The status changes on the invoice, and the XML and a PDF are attached. |
| The buyer's provider rejects it | A comment gives the reason, and Send comes back to send the correction. |
| Purchase Invoice is submitted | Nothing is sent, unless *Submit to Authority* is ticked (self-billing). |
| A supplier's e-invoice arrives | It appears under Get Incoming Invoices, to import as a draft bill. |
| A supplier's credit note arrives | The same button makes a draft Debit Note against their invoice, which must be submitted first. |

An hourly job compares the last seven days with Wafeq's own list and repairs anything missed.

## The Wafeq E-Invoice section on invoices

- **Special scenarios:** tick all that apply. The Invoice Transaction Type Code dropdown still counts too.
- **VAT Date:** when the supply was before the invoice date. Not allowed on credit notes.
- **Advance Invoices Settled Here:** these are references. Wafeq does not deduct them, so the lines
  must bill only the remaining amount.
- **Card:** the last 4 digits and the network. Never the full number.
- **Principal's TRN:** for disclosed agent billing.

Delivery and other charges go in the tax table above the VAT row, with the VAT row set to
*On Previous Row Total*, so that VAT covers them.

## Good to know

- An invoice is refused when ERPNext's VAT or total differs from what its lines give.
- An export is marked by itself when the delivery address is outside the UAE and no line is
  standard-rated.
- The PDF is ERPNext's own print. Wafeq provides the XML only.
- Add the company's bank account with its IBAN and tick *Is Company Account*. Invoices then show it as a
  bank transfer, using the account in the invoice's currency or else the default one. Without an IBAN, no payment method is stated, because the FTA rules refuse a bank
  transfer without an account.
- Not used: Wafeq's batch sending and its void call. Cancel an invoice with a full credit note.
- Charges on a supplier's whole invoice are noted on the record and entered by hand.

## Outside the provider folder

- `hooks.py`: the provider line, a check before submit, an hourly job, and the import of incoming
  Wafeq documents. All of them do nothing for other providers.
- `countries/ae/fixtures/custom_field.json`: the `custom_wafeq_*` fields, shown only when the
  company's provider is Wafeq.
- `e_invoice/doctype/wafeq_advance_invoice`: the advance invoices table.

## Tests

On a test site with a UAE company, never a live one:

    WAFEQ_TEST_COMPANY="My Test Company" bench --site <site> run-tests --module einvoice_erpgulf.countries.ae.providers.wafeq.test_wafeq

They need `jsonschema` and `standardwebhooks`, and are skipped when the company or libraries are missing.
