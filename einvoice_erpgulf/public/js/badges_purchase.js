// E-invoice status strip on Purchase Invoice (see einvoice_common.js).
/* global einvoice_render_status_strip */
frappe.ui.form.on("Purchase Invoice", {
    refresh(frm) {
        einvoice_render_status_strip(frm);
    },
});
