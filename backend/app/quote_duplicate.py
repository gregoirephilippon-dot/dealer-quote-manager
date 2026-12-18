"""Create an independent editable quote without copying operational contracts."""
from price_list_versioning import active_version


def _copy_row(conn, table, row, overrides, exclude=("id",)):
    values = {key: row[key] for key in row.keys() if key not in exclude}
    values.update(overrides)
    columns = ", ".join('"' + key.replace('"', '""') + '"' for key in values)
    placeholders = ", ".join("?" for _ in values)
    return conn.execute(
        f'INSERT INTO "{table}" ({columns}) VALUES ({placeholders})',
        tuple(values.values()),
    ).lastrowid


def duplicate_quote(conn, quote_id, company_id):
    """Caller owns transaction; check tenant and use only active DSP for draft."""
    source = conn.execute(
        "SELECT * FROM quotes WHERE id=? AND company_id=?", (quote_id, company_id)
    ).fetchone()
    if source is None:
        raise LookupError("Offre introuvable pour la société active.")
    active_version(conn)
    overrides = {"status": "draft", "price_list_version_id": None,
                 "created_at": conn.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]}
    for field in ("selling_total", "selling_monthly", "selling_per_hour", "pricing_trace_json"):
        if field in source.keys():
            overrides[field] = None
    if "fluid_total" in source.keys():
        overrides["fluid_total"] = 0
    # Copy the immutable imported payload as well (metadata remains original).
    if source["import_id"] is not None:
        imported = conn.execute("SELECT * FROM imports WHERE id=?", (source["import_id"],)).fetchone()
        if imported is None:
            raise ValueError("Source Excel introuvable.")
        overrides["import_id"] = _copy_row(conn, "imports", imported, {})
    new_id = _copy_row(conn, "quotes", source, overrides)
    for table in ("quote_lines", "quote_services", "interventions", "quote_year_indexations"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            if table == "quote_year_indexations":
                continue
            raise RuntimeError(f"Table obligatoire manquante: {table}")
        for row in conn.execute(f'SELECT * FROM "{table}" WHERE quote_id=?', (quote_id,)).fetchall():
            changes = {"quote_id": new_id}
            if table == "quote_lines":
                for field in ("dealer_net_total", "customer_price_total"):
                    if field in row.keys():
                        changes[field] = 0
            _copy_row(conn, table, row, changes)
    return int(new_id)
