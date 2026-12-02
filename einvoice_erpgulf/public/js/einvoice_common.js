// Shared UI helpers for Sales Invoice and Purchase Invoice forms.
//
// Labels that differ per country (the tax authority's short name, what the
// provider is called) come from the company's country profile through one
// whitelisted call, cached per company for the session.

window.einvoice_labels_cache = window.einvoice_labels_cache || {};

function einvoice_ui_labels(company) {
    const cache = window.einvoice_labels_cache;
    if (cache[company]) {
        return Promise.resolve(cache[company]);
    }
    return frappe
        .call({
            method: "einvoice_erpgulf.core.registry.get_ui_labels",
            args: { company: company },
        })
        .then((r) => {
            cache[company] = r.message || {};
            return cache[company];
        })
        .catch(() => ({}));
}

// The invoice's e-invoice status as [label, colour], or null before it is
// sent.
function einvoice_status(frm, labels) {
    const authority = labels.authority || "Tax Authority";
    const provider = labels.provider_short || "Provider";
    const einvoice = (frm.doc.custom_einvoice_status || "").toUpperCase();
    const reporting = (frm.doc.custom_reporting_status || "").toUpperCase();

    if (einvoice === "FAILED" || reporting === "FAILED" || reporting === "REJECTED") {
        return [reporting === "REJECTED" ? authority + " Rejected" : authority + " Failed", "#E0232E"];
    } else if (einvoice === "SUCCESS" && reporting === "REPORTED") {
        return [authority + " Reported", "#23B33A"];
    } else if (einvoice === "SUCCESS" && reporting === "DELIVERED") {
        return ["Delivered", "#23B33A"];
    } else if (einvoice === "SUCCESS" && reporting === "PENDING") {
        return [authority + " Pending", "#F29D1C"];
    } else if (einvoice === "SUCCESS" && reporting === "NOT REPORTED") {
        return ["Not Reported", "#8A8F94"];
    } else if (einvoice === "SUCCESS") {
        return ["Sent to " + provider, "#2F6FD6"];
    }
    return null;
}

// E-invoice status strip across the top of the form sidebar, above the party
// and invoice name, for a company with e-invoicing set up: the invoice's
// e-invoice status in its colour (amber before it is sent). While the company
// submits to a Sandbox or Pre-Production environment (E-Invoice Settings >
// Environment) the strip starts with that, e.g. "Sandbox Mode · FTA Reported".
function einvoice_render_status_strip(frm) {
    const sidebar = frm.sidebar && frm.sidebar.sidebar;
    if (!sidebar) {
        return;
    }
    sidebar.find(".einvoice-status-strip").remove();
    if (frm.is_new() || !frm.doc.company) {
        return;
    }
    einvoice_ui_labels(frm.doc.company).then((labels) => {
        const environment = labels.environment;
        if (!environment) {
            return; // e-invoicing is not set up for this company
        }
        const authority = labels.authority || __("the tax authority");
        const status = einvoice_status(frm, labels);
        const test = environment !== "Production";

        let text = status ? status[0] : __("Not Submitted");
        let hint = __("E-Invoice Status");
        if (test) {
            text = __("{0} Mode", [__(environment)]) + " · " + text;
            hint = __("Test submission, not reported to {0}. Set in E-Invoice Settings > Environment.", [
                authority,
            ]);
        } else if (!status) {
            text = __("E-Invoice") + " · " + text;
        }
        const colours = status
            ? "background:" + status[1] + ";color:#fff;"
            : "background:var(--bg-amber);color:var(--text-on-amber);";

        sidebar.find(".einvoice-status-strip").remove();
        $(
            '<div class="einvoice-status-strip" title="' +
                frappe.utils.escape_html(hint) +
                '" style="' +
                colours +
                "text-align:center;font-size:13px;font-weight:600;line-height:18px;padding:6px 8px" +
                '">' +
                frappe.utils.escape_html(text) +
                "</div>"
        ).insertBefore(sidebar.find(".sidebar-meta-details").first());
    });
}
