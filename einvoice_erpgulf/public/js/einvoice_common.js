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
