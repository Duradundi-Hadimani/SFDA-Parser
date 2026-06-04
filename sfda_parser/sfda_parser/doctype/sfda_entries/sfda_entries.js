// Copyright (c) 2026, seyfert and contributors

const ADE_FIELD_LABELS = {
  reference_number: "NCMDR / Reference",
  manufacturer: "Manufacturer",
  product_trade_name: "Product / Trade Name",
  model: "Model",
  authorized_representative: "Authorized Representative",
  problem_reason: "Problem / Reason",
  action: "Corrective Action",
};

function format_ade_value(value) {
  if (!value) {
    return "—";
  }
  return frappe.utils.escape_html(String(value)).replace(/\n/g, "<br>");
}

function build_ade_dialog_html(frm, data) {
  let rows = "";
  for (const [key, label] of Object.entries(ADE_FIELD_LABELS)) {
    rows += `<tr>
      <td class="text-muted" style="width:35%;vertical-align:top;"><b>${label}</b></td>
      <td>${format_ade_value(data[key])}</td>
    </tr>`;
  }

  const erp_count = (frm.doc.device_list || []).length;
  const pdf_count = data.device_list_from_pdf_count || 0;

  let device_section = `<hr><p><b>Device list saved in ERP:</b> ${erp_count} row(s)</p>`;
  device_section += `<p><b>Device rows parsed from PDF (live):</b> ${pdf_count}</p>`;
  if (data.pdf_parse_error) {
    device_section += `<p class="text-danger"><b>PDF note:</b> ${format_ade_value(
      data.pdf_parse_error
    )}</p>`;
  }
  if (pdf_count > 0 && data.device_list_from_pdf) {
    device_section += `<table class="table table-bordered table-sm"><thead><tr>
      <th>Material</th><th>Description</th><th>Catalog No</th><th>UDI</th><th>Serial No</th><th>GTIN</th><th>Batch</th>
    </tr></thead><tbody>`;
    data.device_list_from_pdf.forEach((row) => {
      device_section += `<tr>
        <td>${format_ade_value(row.material)}</td>
        <td>${format_ade_value(row.material_description)}</td>
        <td>${format_ade_value(row.catalog_number)}</td>
        <td>${format_ade_value(row.udi)}</td>
        <td>${format_ade_value(row.serial_no)}</td>
        <td>${format_ade_value(row.gstn)}</td>
        <td>${format_ade_value(row.batch)}</td>
      </tr>`;
    });
    device_section += "</tbody></table>";
  }

  const url_line = data.detail_url
    ? `<p class="text-muted small">Source: ${format_ade_value(data.detail_url)}</p>`
    : "";

  const pdf_link = frm.doc.detail_pdf
    ? `<p><a href="${frappe.utils.escape_html(frm.doc.detail_pdf)}" target="_blank" rel="noopener">
        ${__("Download original PDF")}</a></p>`
    : "";

  return `<div style="max-height:65vh;overflow:auto;">
    <p class="text-muted small">Loaded via ERP server — ADE may be blocked in your local browser.</p>
    ${pdf_link}
    ${url_line}
    <table class="table table-bordered">${rows}</table>
    ${device_section}
  </div>`;
}

frappe.ui.form.on("SFDA Entries", {
  refresh(frm) {
    frm.add_custom_button(
      __("View ADE details"),
      () => {
        frappe.call({
          method: "sfda_parser.api.sfda_scraper.get_ade_publish_details",
          args: {
            sfda_entries_name: frm.doc.name,
            include_device_list_from_pdf: 1,
          },
          freeze: true,
          freeze_message: __("Loading from ADE (server)..."),
          callback(r) {
            if (!r.message) {
              return;
            }
            const d = new frappe.ui.Dialog({
              title: __("ADE Publish Details"),
              size: "large",
              fields: [{ fieldtype: "HTML", fieldname: "body" }],
              primary_action_label: __("Close"),
              primary_action() {
                d.hide();
              },
            });
            d.fields_dict.body.$wrapper.html(build_ade_dialog_html(frm, r.message));
            d.show();

            const needs_save =
              (r.message.detail_url && !frm.doc.ade_detail_url) ||
              (r.message.manufacturer && !frm.doc.manufacturer);
            if (r.message.detail_url && !frm.doc.ade_detail_url) {
              frm.set_value("ade_detail_url", r.message.detail_url);
            }
            if (r.message.manufacturer && !frm.doc.manufacturer) {
              frm.set_value("manufacturer", r.message.manufacturer);
            }
            if (needs_save) {
              frm.save();
            }
          },
        });
      },
      __("Actions")
    );
  },
});
