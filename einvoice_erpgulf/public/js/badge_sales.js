// E-invoice status strip on Sales Invoice (see einvoice_common.js).
/* global einvoice_render_status_strip */
frappe.ui.form.on("Sales Invoice", {
    refresh(frm) {
        einvoice_render_status_strip(frm);
    },
});
