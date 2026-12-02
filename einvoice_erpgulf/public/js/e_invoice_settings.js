frappe.ui.form.on("E-Invoice Settings", {
    company: function (frm) {
        set_provider_label(frm);
    },

    refresh: function (frm) {
        set_provider_label(frm);
        if (frm.is_new()) {
            return;
        }

        function show_json(title, response) {
            const pretty = JSON.stringify(response, null, 2);
            frappe.msgprint({
                title: __(title),
                message: `<pre style="white-space:pre-wrap;background:#f6f8fa;padding:12px;
                    border-radius:6px;max-height:400px;overflow:auto;font-size:12px;">${frappe.utils.escape_html(pretty)}</pre>`,
                wide: true
            });
        }

        frm.add_custom_button(__("Verify Token"), function () {
            frappe.call({
                method: "einvoice_erpgulf.core.verify_token.verify_auth",
                args: { company: frm.doc.company, provider_settings: frm.doc.name },
                freeze: true,
                freeze_message: __("Verifying..."),
                callback: function (r) {
                    show_json("Verify Result", r.message);
                    frm.reload_doc();
                }
            });
        }, __("E-Invoicing"));

        frm.add_custom_button(__("Get Participant Details"), function () {
            frappe.call({
                method: "einvoice_erpgulf.core.verify_token.get_participant_details",
                args: { company: frm.doc.company, provider_settings: frm.doc.name },
                freeze: true,
                freeze_message: __("Fetching..."),
                callback: function (r) {
                    show_json("Participant Details", r.message);
                }
            });
        }, __("E-Invoicing"));

        frm.add_custom_button(__("Subscribe Webhook"), function () {
            frappe.call({
                method: "einvoice_erpgulf.core.webhook.register_webhook",
                args: { company: frm.doc.company, provider_settings: frm.doc.name },
                freeze: true,
                freeze_message: __("Subscribing Webhook..."),
                callback: function (r) {
                    show_json("Webhook Subscribed", r.message);
                    frm.reload_doc();
                }
            });
        }, __("E-Invoicing"));

        frm.add_custom_button(__("Get Subscription"), function () {
            frappe.call({
                method: "einvoice_erpgulf.core.webhook.custom_get_subscription",
                args: { company: frm.doc.company, provider_settings: frm.doc.name },
                freeze: true,
                freeze_message: __("Fetching Subscription..."),
                callback: function (r) {
                    show_json("Webhook Subscription", r.message);
                }
            });
        }, __("E-Invoicing"));
        frm.add_custom_button(__("Delete Webhook"), function () {
            frappe.prompt(
                { fieldname: "uuid", fieldtype: "Data", label: __("Subscription UUID"), default: frm.doc.webhook_uuid, reqd: 1 },
                (v) => {
                    frappe.call({
                        method: "einvoice_erpgulf.core.webhook.delete_webhook",
                        args: { company: frm.doc.company, provider_settings: frm.doc.name, uuid: v.uuid },
                        freeze: true,
                        freeze_message: __("Deleting Webhook..."),
                        callback: function (r) {
                            show_json("Webhook Deleted", r.message);
                            frm.reload_doc();
                        }
                    });
                },
                __("Delete Webhook Subscription"),
                __("Delete")
            );
        }, __("E-Invoicing"));

        frm.add_custom_button(__("Webhook Logs"), function () {
            if (!frm.doc.webhook_uuid) {
                frappe.msgprint(__("Subscribe the webhook first."));
                return;
            }
            frappe.call({
                method: "einvoice_erpgulf.core.webhook.get_webhook_deliveries",
                args: { company: frm.doc.company, provider_settings: frm.doc.name },
                freeze: true,
                freeze_message: __("Fetching Webhook Logs..."),
                callback: function (r) {
                    show_json("Webhook Delivery Logs", r.message);
                }
            });
        }, __("E-Invoicing"));
    }
});

// The Provider field takes the country's wording (Accredited Service Provider
// in the UAE and Oman, Peppol Access Point in Belgium).
function set_provider_label(frm) {
    if (!frm.doc.company) {
        return;
    }
    frappe
        .xcall("einvoice_erpgulf.core.registry.get_ui_labels", { company: frm.doc.company })
        .then((labels) => {
            if (labels && labels.provider_label) {
                frm.set_df_property("provider", "label", __(labels.provider_label));
            }
        });
}
