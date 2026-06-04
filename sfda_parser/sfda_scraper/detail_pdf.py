"""Parse Affected Device List tables from ADE detail PDFs."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

import pdfplumber

# Order matters: more specific aliases are checked first within each field.
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "catalog_number": (
        "product code / part number",
        "product code",
        "manufacturer's product number/catalog number",
        "product number/catalog number",
        "catalogue number",
        "catalog number",
        "model number (ref)",
        "model number",
        "model no",
        "model #",
        "product number",
        "part number",
        "item number",
        "list number",
        "system code",
        "unit model",
        "article no",
        "ref. number",
        "ref#",
        "ref no",
        "catalog no",
        "catalogue no",
        "material n° (upn)",
        "material n°",
        "material id",
        "upn",
        "ref",
    ),
    "material_description": (
        "material description",
        "product description",
        "model description",
        "material desc",
        "description",
        "product code",
    ),
    "serial_no": (
        "unit serial number",
        "unit serial no",
        "system serial number",
        "system serial no",
        "affected serial numbers",
        "lot/serial number",
        "serial numbers",
        "serial number",
        "serial no.",
        "serial no",
        "batch lot",
        "lot id",
        "lot no.",
        "lot no",
        "lot",
    ),
    "udi": (
        "udi number",
        "udi code",
        "udi impacted",
        "unique device identifier",
        "basic udi di",
        "basic udi-di",
        "udi di",
        "udi-di",
        "udi - di",
        "udi",
    ),
    "material": (
        "affected product name",
        "commercial name",
        "device name",
        "material",
        "product name",
        "model name",
        "product/trade name",
        "trade name",
        "brand name",
        "system model",
        "unit model",
    ),
    "gstn": (
        "gtin number",
        "gtin",
        "gstn",
        "gtn",
    ),
    "batch": (
        "affected lot numbers",
        "batch / lot number",
        "batch/lot number",
        "lot / batch n°",
        "lot numbers",
        "lot number",
        "batch",
    ),
}

# Map fields in specificity order so e.g. "model number" maps to catalog_number, not material.
FIELD_PRIORITY = (
    "catalog_number",
    "material_description",
    "serial_no",
    "udi",
    "material",
    "gstn",
    "batch",
)

PRODUCT_SECTION_KEYWORDS = (
    "affected device",
    "affected devices",
    "impacted product",
    "affected product",
    "affected products",
    "product table",
    "table 1",
    "affected product information",
    "affected product details",
    "product affected",
    "product details",
    "list of affected",
    "affected device list",
    "device list",
    "3. affected products",
    "how to identify them",
    "detail on affected devices",
)

FORM_TABLE_KEYWORDS = (
    "signature",
    "phone number",
    "fax",
    "e-mail",
    "email address",
    "printed name",
    "facility name",
    "purchased directly",
    "end user with",
    "quantity for return",
    "customer contact",
    "account/organisation",
    "qty sent",
    "qty to return",
    "quantity distributed",
    "quantity in inventory",
    "quantity being returned",
    "customer po",
    "po no.",
    "job-no.",
    "distributor",
    "distribution dates",
    "actions to be",
    "recalibration needed",
    "pressure circ-value",
    "software name",
    "previous range",
    "updated range",
    "previous target",
    "updated target",
)

# Section titles / narrative blocks mis-detected as product tables.
NON_PRODUCT_HEADER_KEYWORDS = (
    "affected product information table",
    "please follow your local",
    "correction letter dated",
    "figure ",
    "this issue may potentially result",
    "product(s) distributed",
    "name/title",
    "analyte",
    # NOTE: do not include generic table columns like expiry/manufacturing dates here.
    # They can appear in real affected-product tables.
)


def _is_strong_product_header(header_text: str) -> bool:
    # Accept product tables even if they include operational columns like distribution/expiry dates.
    strong_terms = (
        "udi",
        "gtin",
        "catalog",
        "catalogue",
        "batch",
        "lot",
        "serial",
        "product description",
        "material description",
        "device name",
        "product name",
        "trade name",
        "system model",
        "unit model",
    )
    if sum(1 for t in strong_terms if t in header_text) >= 2:
        return True
    # Installed-base / distribution list tables (e.g. System Model + Unit serial number).
    if "system model" in header_text and "serial" in header_text:
        return True
    if "unit model" in header_text and "serial" in header_text:
        return True
    return False


@dataclass
class DeviceRow:
    material: str
    material_description: str
    catalog_number: str
    udi: str
    serial_no: str
    gstn: str
    batch: str

    def as_dict(self) -> dict[str, str]:
        return {
            "material": self.material,
            "material_description": self.material_description,
            "catalog_number": self.catalog_number,
            "udi": self.udi,
            "serial_no": self.serial_no,
            "gstn": self.gstn,
            "batch": self.batch,
        }


def _normalize_header(cell: str | None) -> str:
    if not cell:
        return ""
    return re.sub(r"\s+", " ", str(cell).strip().lower())


def _header_matches(header: str, alias: str) -> bool:
    if not header or not alias:
        return False
    if header == alias:
        return True
    if len(header) <= 3 or len(alias) <= 3:
        return False
    # e.g. header "product" must not match alias "product code"
    if len(header) < len(alias) and header in alias:
        return False
    return alias in header or header in alias


def _map_columns_base(header_row: list) -> dict[str, int]:
    normalized = [_normalize_header(c) for c in header_row]
    mapping: dict[str, int] = {}
    used_indices: set[int] = set()

    for field in FIELD_PRIORITY:
        aliases = sorted(HEADER_ALIASES[field], key=len, reverse=True)
        for idx, header in enumerate(normalized):
            if idx in used_indices or not header:
                continue
            if any(_header_matches(header, alias) for alias in aliases):
                mapping[field] = idx
                used_indices.add(idx)
                break

    return mapping


def _apply_column_heuristics(header_row: list, mapping: dict[str, int]) -> dict[str, int]:
    """GE-style tables: product name in column 0 with an empty header cell."""
    normalized = [_normalize_header(c) for c in header_row]
    used_indices = set(mapping.values())

    if (
        "material" not in mapping
        and len(normalized) > 0
        and not normalized[0]
        and 0 not in used_indices
    ):
        mapping["material"] = 0

    # When both system and unit serial columns exist, prefer unit serial number.
    for idx, header in enumerate(normalized):
        if "unit serial" in header:
            mapping["serial_no"] = idx
            break

    return mapping


def _map_columns(header_row: list) -> dict[str, int] | None:
    mapping = _apply_column_heuristics(header_row, _map_columns_base(header_row))
    if len(mapping) < 2:
        return None
    return mapping


def _get_cell_value(cells: list, idx: int | None) -> str:
    """Read cell; try adjacent columns when pdfplumber shifts values off header."""
    if idx is None or idx >= len(cells):
        return ""
    for try_idx in (idx, idx - 1, idx + 1):
        if 0 <= try_idx < len(cells) and cells[try_idx] is not None:
            val = str(cells[try_idx]).strip()
            if val:
                return val
    return ""


def _row_from_cells(cells: list, mapping: dict[str, int]) -> DeviceRow | None:
    def get(field: str) -> str:
        return _get_cell_value(cells, mapping.get(field))

    row = DeviceRow(
        material=get("material"),
        material_description=get("material_description"),
        catalog_number=get("catalog_number"),
        udi=get("udi"),
        serial_no=get("serial_no"),
        gstn=get("gstn"),
        batch=get("batch"),
    )

    if not any(row.as_dict().values()):
        return None

    return row


def _is_form_table(header_row: list) -> bool:
    text = " ".join(_normalize_header(c) for c in header_row)
    if not any(keyword in text for keyword in FORM_TABLE_KEYWORDS):
        return False
    # If it's clearly an affected-product table, don't treat it as a response/form table.
    return not _is_strong_product_header(text)


def _is_product_table(
    header_row: list, page_text: str, mapping: dict[str, int] | None = None
) -> bool:
    header_text = " ".join(_normalize_header(c) for c in header_row)
    page_lower = page_text.lower()

    if _is_form_table(header_row):
        return False

    # Section numbering only (e.g. "3. affected products") — not a column header row.
    normalized_headers = [_normalize_header(c) for c in header_row if _normalize_header(c)]
    if normalized_headers and all(
        re.match(r"^\d+\.\s", h) or h in ("affected products", "actions to be taken")
        for h in normalized_headers
    ):
        return False

    if mapping is None:
        mapping = _map_columns(header_row)

    # If headers map cleanly and look product-like, accept even if they contain unrelated columns.
    if mapping and len(mapping) >= 2 and _is_strong_product_header(header_text):
        return True

    if any(keyword in header_text for keyword in NON_PRODUCT_HEADER_KEYWORDS):
        return False

    # Appendix-style tables (system code + commercial name) without section keywords.
    if mapping and len(mapping) >= 2:
        return True

    product_header_terms = (
        "catalog",
        "model",
        "product",
        "udi",
        "gtin",
        "serial",
        "lot",
        "material",
        "ref",
        "part",
        "device",
        "batch",
        "system",
        "commercial",
    )
    product_term_count = sum(1 for term in product_header_terms if term in header_text)

    if any(keyword in page_lower for keyword in PRODUCT_SECTION_KEYWORDS):
        return product_term_count >= 1

    return product_term_count >= 2


def parse_affected_device_list(pdf_bytes: bytes) -> list[DeviceRow]:
    table_devices: list[DeviceRow] = []
    all_lines: list[str] = []

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            all_lines.extend(_normalize_lines(text))

            for table in page.extract_tables() or []:
                if not table or len(table) < 2:
                    continue

                header = table[0]
                mapping = _map_columns(header)
                if not mapping:
                    continue

                if not _is_product_table(header, text, mapping=mapping):
                    continue

                for row in table[1:]:
                    device = _row_from_cells(row, mapping)
                    if device:
                        table_devices.append(device)

    summary, text_rows = _parse_text_content(all_lines)

    if table_devices:
        return _enrich_table_devices_from_text(table_devices, summary, text_rows)

    return _devices_from_text_only(summary, text_rows)


_LABEL_RE = re.compile(
    r"^\s*(?P<label>"
    r"product\s*/\s*trade\s*name|product\s*trade\s*name|product\s*name|trade\s*name|"
    r"udi\s*[- ]?\s*di|udi\s*di|udi|"
    r"eu\s*-\s*srn|srn|"
    r"serial\s*no\.?|serial\s*number|serial\s*numbers|affected\s*serial\s*numbers|"
    r"catalog\s*(no|number|ue)\.?|catalogue\s*(no|number)\.?|article\s*no\.?|"
    r"material\s*(id|no|n°)\.?|ref\.?\s*(no|number)\.?|"
    r"product\s*description|material\s*description|"
    r"medical\s*devices\s*affected|affected\s*product[s]?"
    # Some PDFs use "UDI DI 0123..." (no colon). Allow optional colon.
    r")\s*(?:\:\s*)?(?P<value>.*)\s*$",
    re.IGNORECASE,
)

_STOP_LABEL_RE = re.compile(
    r"^\s*(product|trade|udi|eu\s*-\s*srn|srn|serial|catalog|catalogue|article|material|ref|"
    r"e-?mail|date|corrective|action|id)\b",
    re.IGNORECASE,
)

_SYSTEMS_LIST_LABEL_RE = re.compile(
    r"^\s*to\s+all\s+user[s]?\s+of\s+(?:the\s+)?following\s+systems?\s*:?\s*(?P<value>.*)\s*$",
    re.IGNORECASE,
)

_SRN_TOKEN_RE = re.compile(r"\b[A-Z]{2}-MF-\d{9}\b")
_UDI_TOKEN_RE = re.compile(r"\b\d{8,20}\b")
_CODE_LINE_RE = re.compile(
    r"^\s*(?P<code>(?:WM|REF|REF\.|PN|P\/N|CAT|CAT\.|MDL|MODEL)?\s*[A-Z0-9]{1,6}[\s\-]?[0-9][\w\-\/]{1,})\s*$",
    re.IGNORECASE,
)
_LIST_CODE_PREFIX_RE = re.compile(r"^\s*(WM|REF\.?|PN|P\/N|CAT\.?|MDL|MODEL)\b", re.IGNORECASE)


def _has_text_product_anchors(lines: list[str]) -> bool:
    joined = "\n".join(lines).lower()
    if any(k in joined for k in PRODUCT_SECTION_KEYWORDS):
        return True
    if "medical devices affected" in joined:
        return True
    if "udi-di" in joined or "udi di" in joined:
        return True
    if "affected serial" in joined:
        return True
    if _SRN_TOKEN_RE.search(joined):
        return True
    return False


def _normalize_lines(text: str) -> list[str]:
    if not text:
        return []
    raw_lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return [line for line in raw_lines if line]


def _collect_following_values(lines: list[str], start_idx: int) -> tuple[list[str], int]:
    values: list[str] = []
    idx = start_idx
    while idx < len(lines):
        line = lines[idx].strip()
        if not line:
            idx += 1
            continue
        if _LABEL_RE.match(line) or _STOP_LABEL_RE.match(line):
            break
        values.append(line)
        idx += 1
    return values, idx


def _fill_missing_fields(
    base: DeviceRow, overlay: DeviceRow | dict[str, str]
) -> DeviceRow:
    """Keep table/base values; only fill fields that are empty from overlay (text)."""
    overlay_dict = overlay.as_dict() if isinstance(overlay, DeviceRow) else overlay
    base_dict = base.as_dict()
    merged = {
        field: base_dict[field] or (overlay_dict.get(field) or "")
        for field in base_dict
    }
    return DeviceRow(**merged)


def _normalize_match_key(value: str) -> str:
    return re.sub(r"\s+", "", value.strip().upper())


def _row_match_keys(row: DeviceRow) -> list[str]:
    keys: list[str] = []
    for field in ("serial_no", "catalog_number"):
        val = getattr(row, field, "").strip()
        if val:
            keys.append(_normalize_match_key(val))
    return keys


def _text_row_index(text_rows: list[DeviceRow]) -> dict[str, DeviceRow]:
    index: dict[str, DeviceRow] = {}
    for row in text_rows:
        for key in _row_match_keys(row):
            index.setdefault(key, row)
    return index


def _enrich_table_devices_from_text(
    table_devices: list[DeviceRow],
    summary: dict[str, str],
    text_rows: list[DeviceRow],
) -> list[DeviceRow]:
    """Table rows win; fill empty columns from document-level text and per-row text matches."""
    text_index = _text_row_index(text_rows)
    enriched: list[DeviceRow] = []

    for row in table_devices:
        filled = _fill_missing_fields(row, summary)
        for key in _row_match_keys(row):
            if key in text_index:
                filled = _fill_missing_fields(filled, text_index[key])
                break
        enriched.append(filled)

    return enriched


def _new_empty_row() -> DeviceRow:
    return DeviceRow(
        material="",
        material_description="",
        catalog_number="",
        udi="",
        serial_no="",
        gstn="",
        batch="",
    )


def _parse_summary_kv(lines: list[str]) -> dict[str, str]:
    extracted: dict[str, str] = {}
    idx = 0
    while idx < len(lines):
        systems_match = _SYSTEMS_LIST_LABEL_RE.match(lines[idx])
        if systems_match:
            if extracted.get("material"):
                idx += 1
                continue
            value = (systems_match.group("value") or "").strip()
            idx += 1
            value, idx = _collect_system_list_values(lines, idx, value)
            if value and "," in value:
                extracted["material"] = value
            continue

        match = _LABEL_RE.match(lines[idx])
        if not match:
            idx += 1
            continue

        label = _normalize_header(match.group("label"))
        value = (match.group("value") or "").strip()
        idx += 1

        if label in ("udi-di", "udi di", "udi"):
            if value:
                tokens = _UDI_TOKEN_RE.findall(value)
                value = ", ".join(tokens) if tokens else value
            extra, idx = _collect_following_values(lines, idx)
            if extra:
                tokens = _UDI_TOKEN_RE.findall(" ".join(([value] if value else []) + extra))
                value = ", ".join(tokens) if tokens else " ".join(([value] if value else []) + extra).strip()
            extracted["udi"] = value
            continue

        if label in ("eu-srn", "srn"):
            tokens = _SRN_TOKEN_RE.findall(value) if value else []
            if not tokens:
                extra, idx = _collect_following_values(lines, idx)
                tokens = _SRN_TOKEN_RE.findall(" ".join(extra))
            if tokens:
                extracted["serial_no"] = ", ".join(dict.fromkeys(tokens))
            continue

        if label in ("product / trade name", "product trade name", "product name", "trade name"):
            if not value:
                extra, idx = _collect_following_values(lines, idx)
                value = " ".join(extra).strip()
            extracted["material"] = value
            continue

        if label.startswith("affected product") or label.startswith("medical devices affected"):
            if value and not value.strip().startswith("("):
                extracted["material"] = value
            continue

        if label in ("product description", "material description"):
            if not value:
                extra, idx = _collect_following_values(lines, idx)
                value = " ".join(extra).strip()
            extracted["material_description"] = value
            continue

        idx += 0

    return {k: v for k, v in extracted.items() if v}


def _parse_text_content(all_lines: list[str]) -> tuple[dict[str, str], list[DeviceRow]]:
    if not all_lines:
        return {}, []

    # Avoid generating rows from generic narrative PDFs.
    if not _has_text_product_anchors(all_lines):
        return {}, []

    summary = _parse_summary_kv(all_lines)
    list_rows = _parse_product_list_pairs(all_lines)

    if not list_rows:
        return summary, []

    text_rows = [_fill_missing_fields(row, summary) for row in list_rows]
    return summary, text_rows


def _devices_from_text_only(
    summary: dict[str, str], text_rows: list[DeviceRow]
) -> list[DeviceRow]:
    if text_rows:
        return text_rows
    if summary:
        return [_fill_missing_fields(_new_empty_row(), summary)]
    return []


def _is_section_header_line(line: str) -> bool:
    """Short headings like 'Basic devices' / 'Sales variants' — not product rows."""
    if "," in line or _CODE_LINE_RE.match(line):
        return False
    # Don't treat all-caps product families (e.g. MEDUMAT, ARTIS) as section headers.
    if re.search(r"\b[A-Z]{2,}\b", line):
        return False
    words = line.split()
    return len(line) < 40 and len(words) <= 4


def _is_product_family_line(line: str) -> bool:
    """Trade name without variant detail, e.g. 'MEDUMAT Standard²'."""
    if "," in line or _CODE_LINE_RE.match(line) or _is_section_header_line(line):
        return False
    # Avoid treating narrative fragments as product family lines.
    # - Only consider ASCII digits (many product names include unicode superscripts like ²)
    # - Require a token that looks like an upper-case name (e.g. MEDUMAT, ARTIS)
    if re.search(r"[0-9]", line):
        return False
    if not re.search(r"\b[A-Z]{2,}\b", line):
        return False
    return len(line) <= 60 and line[0:1].isalpha()


def _collect_system_list_values(lines: list[str], start_idx: int, first_value: str) -> tuple[str, int]:
    collected: list[str] = [first_value] if first_value else []
    idx = start_idx
    while idx < len(lines):
        line = lines[idx].strip()
        if not line:
            idx += 1
            continue
        if _LABEL_RE.match(line) or _STOP_LABEL_RE.match(line):
            break
        # Stop when narrative/questions begin.
        if ":" in line or len(line) > 80:
            break
        # Prefer list-like lines (comma-separated items).
        if "," not in line and not line.endswith(","):
            break
        collected.append(line)
        idx += 1
    value = ", ".join([v.strip().strip(",") for v in collected if v.strip()]).strip()
    return value, idx


def _parse_product_list_pairs(lines: list[str]) -> list[DeviceRow]:
    """Parse code-then-description blocks: WM 28710-01 → serial_no, next line → material_description."""
    rows: list[DeviceRow] = []

    # Only attempt this parser if the PDF actually contains code-like lines.
    # Without this, narrative PDFs can generate false positives (dates, IDs, etc.).
    if not any(_LIST_CODE_PREFIX_RE.match(line) for line in lines):
        return []

    current_material = ""
    is_in_affected_section = False
    pending_serial = ""
    pending_description: list[str] = []

    def flush_row() -> None:
        nonlocal pending_serial, pending_description
        description = " ".join(pending_description).strip()
        if not (current_material or description or pending_serial):
            pending_serial = ""
            pending_description = []
            return
        rows.append(
            DeviceRow(
                material=current_material.strip(),
                material_description=description,
                catalog_number="",
                udi="",
                serial_no=pending_serial.strip(),
                gstn="",
                batch="",
            )
        )
        pending_serial = ""
        pending_description = []

    for line in lines:
        if "medical devices affected" in line.lower():
            is_in_affected_section = True
            continue

        if _LABEL_RE.match(line):
            continue

        code_match = _CODE_LINE_RE.match(line)
        if code_match:
            flush_row()
            pending_serial = re.sub(r"\s+", " ", code_match.group("code")).strip()
            continue

        if _is_section_header_line(line):
            continue

        if _is_product_family_line(line) and not pending_serial and is_in_affected_section:
            current_material = line
            continue

        if pending_serial:
            pending_description.append(line)

    flush_row()
    return [r for r in rows if any(r.as_dict().values())]


def _parse_affected_device_list_from_text(pdf_bytes: bytes) -> list[DeviceRow]:
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        all_lines: list[str] = []
        for page in pdf.pages:
            all_lines.extend(_normalize_lines(page.extract_text() or ""))

    summary, text_rows = _parse_text_content(all_lines)
    return _devices_from_text_only(summary, text_rows)
