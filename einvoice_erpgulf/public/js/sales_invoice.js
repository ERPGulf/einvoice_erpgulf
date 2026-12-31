frappe.ui.form.on("Sales Invoice", {
    refresh(frm) {

        frm.clear_custom_buttons();
        if (
            frm.doc.docstatus === 1 &&
            (
                frm.doc.custom_einvoice_status === "Not Submitted" ||
                ["failed", "rejected"].includes((frm.doc.custom_reporting_status || "").toLowerCase())
            )
        ) {

            frm.add_custom_button(
                __("Send Invoice"),
                () => {

                    frm.call({
                        method: "einvoice_erpgulf.core.submit_sales.send_einvoice",
                        args: {
                            invoice_name: frm.doc.name
                        },
                        freeze: true,
                        freeze_message: __("Generating and sending E-Invoice..."),
                        callback(r) {
                            if (!r.exc) {
                                frappe.msgprint(__("E-Invoice processed successfully"));
                                frm.reload_doc();
                            }
                        }
                    });

                },
                __("E-Invoice")
            );
        }
    }
});
frappe.ui.form.on("Sales Invoice", {
    refresh: function (frm) {
        if (!frm.doc.__islocal && frm.doc.custom_einvoice_status !== "Not Submitted") {

            // Hide Get Document Status once reported
            // const is_reported = (frm.doc.custom_reporting_status || "").toLowerCase() === "reported";
            const is_reported = ["reported", "rejected", "delivered"].includes(
                (frm.doc.custom_reporting_status || "").toLowerCase()
            );
            if (!is_reported) {
                frm.add_custom_button(__('Get Document Status'), function () {
                    frappe.call({
                        method: "einvoice_erpgulf.core.verify_token.get_document_status",
                        args: {
                            invoice_name: frm.doc.name
                        },
                        freeze: true,
                        freeze_message: __("Checking Document Status..."),
                        callback: function (r) {
                            if (r.message) {
                                const envelope = r.message;
                                const httpStatus =
                                    envelope && typeof envelope === "object" && "http_status" in envelope
                                        ? envelope.http_status
                                        : undefined;
                                const res =
                                    envelope && typeof envelope === "object" && "response" in envelope
                                        ? envelope.response
                                        : envelope;
                                const isArray = Array.isArray(res);
                                const isObject = res && typeof res === "object" && !isArray;
                                const primary = isArray ? (res[res.length - 1] || {}) : (isObject ? res : {});
                                const nested = (primary && typeof primary === "object" && primary.data && typeof primary.data === "object")
                                    ? primary.data
                                    : {};

                                const documentId = nested.id ?? primary.id ?? primary.uuid ?? "-";

                                // API call result, shown as before (e.g. "success")
                                const status = primary.status ?? nested.status ?? "-";

                                // Normalised by each ASP's adapter on the server: pending / reported / rejected / failed
                                const STATUS_TEXT = { 1: "pending", 2: "reported", 3: "rejected", 4: "failed" };
                                const reportingStatus =
                                    envelope.reporting_status ?? nested.reporting_status ?? primary.reporting_status ??
                                    STATUS_TEXT[primary.status] ?? frm.doc.custom_reporting_status ?? "-";
                                const reporting = String(reportingStatus).toLowerCase();

                                const rawJson = frappe.utils.escape_html(JSON.stringify(res, null, 2));

                                const isHttpSuccess =
                                    typeof httpStatus === "number" && httpStatus >= 200 && httpStatus < 300;
                                const indicator = !isHttpSuccess || ["rejected", "failed"].includes(reporting)
                                    ? "red"
                                    : (["reported", "delivered"].includes(reporting) ? "green" : "orange");

                                const html = `
                                    <p><b>HTTP Status:</b> ${frappe.utils.escape_html(String(httpStatus ?? "-"))}</p>
                                    <p><b>Document ID:</b> ${frappe.utils.escape_html(String(documentId))}</p>
                                    <p><b>Status:</b> ${frappe.utils.escape_html(String(status))}</p>
                                    <p><b>Reporting Status:</b> ${frappe.utils.escape_html(String(reportingStatus))}</p>
                                    <p style="margin-top:12px;"><b>Response</b></p>
                                    <pre style="white-space:pre-wrap;background:#f6f8fa;padding:12px;border-radius:6px;max-height:400px;overflow:auto;font-size:12px;">${rawJson}</pre>
                                `;

                                frappe.msgprint({
                                    title: __("Document Status"),
                                    message: html,
                                    indicator: indicator,
                                    wide: true
                                });

                                frm.reload_doc();
                            }
                        }
                    });
                });
            }

            // Hide XML / PDF buttons if already attached
            const attachments = (frm.get_docinfo() && frm.get_docinfo().attachments) || [];
            const is_rejected = (frm.doc.custom_reporting_status || "").toLowerCase() === "rejected";
            const has_ext = (ext) => attachments.some(a =>
                ((a.file_name || a.file_url || "").toLowerCase()).endsWith(ext)
            );
            const has_xml = has_ext(".xml");
            const has_pdf = has_ext(".pdf");

            if (!has_xml && !is_rejected) {
                frm.add_custom_button(__('XML'), function () {
                    frappe.call({
                        method: "einvoice_erpgulf.core.attach.get_document_xml",
                        args: {
                            doctype: "Sales Invoice",
                            invoice_name: frm.doc.name
                        },
                        freeze: true,
                        freeze_message: __("Fetching Document XML..."),
                        callback: function (r) {
                            if (r.message && r.message.file_url) {
                                frappe.msgprint({
                                    title: __("Document XML"),
                                    message: `<p>XML fetched and attached to this invoice.</p><p><a href="${r.message.file_url}" target="_blank">${__("Open XML")}</a></p>`,
                                    indicator: "green"
                                });
                                frm.reload_doc();
                            }
                        }
                    });
                }, __('Get Document'));
            }

            if (!has_pdf && !is_rejected) {
                frm.add_custom_button(__('PDF'), function () {
                    frappe.call({
                        method: "einvoice_erpgulf.core.attach.get_document_pdf",
                        args: {
                            doctype: "Sales Invoice",
                            invoice_name: frm.doc.name
                        },
                        freeze: true,
                        freeze_message: __("Fetching Document PDF..."),
                        callback: function (r) {
                            if (r.message && r.message.file_url) {
                                frappe.msgprint({
                                    title: __("Document PDF"),
                                    message: `<p>PDF fetched and attached to this invoice.</p><p><a href="${r.message.file_url}" target="_blank">${__("Open PDF")}</a></p>`,
                                    indicator: "green"
                                });
                                frm.reload_doc();
                            }
                        }
                    });
                }, __('Get Document'));
            }
        }
    }
});

frappe.ui.form.on("Sales Invoice", {
    refresh(frm) {
        toggle_return_against_field(frm);
    },

    company(frm) {
        toggle_return_against_field(frm);
    },

    is_return(frm) {
        toggle_return_against_field(frm);
    }
});

function toggle_return_against_field(frm) {
    if (!frm.doc.company) {
        frm.set_df_property("custom_return_against_for_einvoice", "hidden", 1);
        return;
    }

    frappe.db.get_value(
        "Company",
        frm.doc.company,
        "custom_allow_creditnote_without_original_invoice_in_the_system"
    ).then((r) => {
        const show_field =
            frm.doc.is_return == 1 &&
            cint(r.message.custom_allow_creditnote_without_original_invoice_in_the_system) == 1;

        frm.set_df_property(
            "custom_return_against_for_einvoice",
            "hidden",
            !show_field
        );
    });
}

frappe.ui.form.on("Sales Invoice", {
    refresh(frm) {
        if (frm.doc.docstatus !== 0) return;
        frm.add_custom_button(__("Get Self-Billed Invoices"), () => {
            frappe.call({
                method: "einvoice_erpgulf.core.incoming.get_self_billed_incoming_invoices",
                callback(r) {
                    const rows = r.message || [];
                    if (!rows.length) {
                        frappe.msgprint(__("No received self-billed invoices waiting."));
                        return;
                    }
                    const d = new frappe.ui.Dialog({
                        title: __("Received Self-Billed Invoices"),
                        fields: [{
                            fieldname: "docname", fieldtype: "Select", label: __("Document"), reqd: 1,
                            options: rows.map(x => x.name),
                        }, {
                            fieldname: "naming_series", fieldtype: "Select", label: __("Series"),
                            options: [""].concat((frappe.meta.get_docfield("Sales Invoice", "naming_series").options || "")
                                .split("\n").filter(Boolean)),
                            description: __("Leave empty to use the default (return series for credit notes)"),
                        }, {
                            fieldname: "item_code", fieldtype: "Link", options: "Item", label: __("Item for all lines"),
                            description: __("Leave empty to match or create items by line name"),
                        }],
                        primary_action_label: __("Create Sales Invoice"),
                        primary_action(values) {
                            d.hide();
                            frappe.call({
                                method: "einvoice_erpgulf.core.incoming.create_sales_invoice_from_self_billed",
                                args: { docname: values.docname, naming_series: values.naming_series, item_code: values.item_code },
                                freeze: true,
                                callback(res) {
                                    const m = res.message || {};
                                    if (m.error) { frappe.msgprint(m.message); return; }
                                    frappe.show_alert({ message: m.message, indicator: "green" });
                                    frappe.set_route("Form", "Sales Invoice", m.sales_invoice);
                                },
                            });
                        },
                    });
                    d.show();
                },
            });
        }, __("Get Items From"));
    },
}); frappe.ui.form.on("Sales Invoice", {
    refresh(frm) {
        const linked = frm.doc.custom_document_id && frm.doc.custom_document_id !== "Not Submitted";
        if (frm.doc.docstatus !== 1 || linked) return;

        frm.add_custom_button(__("Link Dashboard E-Invoice"), () => {
            frappe.prompt([{
                fieldname: "document_id", fieldtype: "Data", reqd: 1,
                label: __("E-Invoice Document ID"),
                description: __("Copy the Document ID from the ASP dashboard")
            }], (v) => {
                frappe.call({
                    method: "einvoice_erpgulf.core.incoming.link_sales_invoice_to_einvoice",
                    args: { invoice_name: frm.doc.name, document_id: v.document_id },
                    freeze: true,
                    callback(r) {
                        if (r.message) {
                            frappe.show_alert({ message: r.message, indicator: "green" });
                            frm.reload_doc();
                        }
                    }
                });
            }, __("Link Dashboard E-Invoice"), __("Link"));
        }, __("E-Invoice"));
    }
});