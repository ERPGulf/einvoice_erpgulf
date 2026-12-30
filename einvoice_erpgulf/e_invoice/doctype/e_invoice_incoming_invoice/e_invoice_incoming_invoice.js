// Copyright (c) 2026, erpgulf.com and contributors
// For license information, please see license.txt

// frappe.ui.form.on("E-Invoice Incoming Invoice", {
// 	refresh(frm) {

// 	},
// });
frappe.ui.form.on("E-Invoice Incoming Invoice", {
    refresh(frm) {
        if (frm.is_new() || frm.doc.status === "Submitted") return;

        const is_self_billed = frm.doc.status === "Self-Billed (Sales)";
        const invoice_doctype = is_self_billed ? "Sales Invoice" : "Purchase Invoice";

        frm.add_custom_button(__("Link to Existing Invoice"), () => {
            frappe.prompt([
                {
                    fieldname: "invoice_name",
                    fieldtype: "Link",
                    options: invoice_doctype,
                    label: __(invoice_doctype),
                    reqd: 1,
                    get_query: () => ({ filters: { docstatus: ["!=", 2] } })
                }
            ], (values) => {
                frappe.call({
                    method: "einvoice_erpgulf.core.incoming.link_incoming_to_existing_invoice",
                    args: {
                        docname: frm.doc.name,
                        invoice_doctype: invoice_doctype,
                        invoice_name: values.invoice_name
                    },
                    freeze: true,
                    callback(r) {
                        if (r.message) {
                            frappe.show_alert({ message: r.message, indicator: "green" });
                            frm.reload_doc();
                        }
                    }
                });
            }, __("Link to Existing {0}", [__(invoice_doctype)]), __("Link"));
        });
    }
});