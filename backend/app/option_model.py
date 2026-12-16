from database import get_connection
from price_list_versioning import catalog_sql


def _to_float(value, default=0.0):
    if value is None:
        return default

    text = str(value).strip().replace(" ", "").replace(",", ".")
    if not text:
        return default

    try:
        return float(text)
    except ValueError:
        return default


def _norm(value):
    if value is None:
        return ""
    return str(value).strip()



class CatalogOptionError(RuntimeError):
    """An obsolete DSP option must not enter a quote calculation."""


def is_open_draft(conn, quote_id):
    row = conn.execute("""SELECT status, EXISTS(
        SELECT 1 FROM contracts c WHERE c.quote_id=q.id
        AND COALESCE(c.status,'') <> 'draft') FROM quotes q WHERE q.id=?""", (quote_id,)).fetchone()
    return bool(row and row[0] == "draft" and not row[1])


def _catalog_item(conn, catalog, reference):
    if not reference:
        return None
    return conn.execute(f"SELECT * FROM {catalog} WHERE part_no=?", (reference,)).fetchone()


def _known_catalog_reference(conn, reference):
    # Membership only, never read an archived price for a draft.
    return bool(reference and conn.execute(
        "SELECT 1 FROM price_list_items WHERE part_no=? LIMIT 1", (reference,)
    ).fetchone())


def _obsolete(reference):
    return CatalogOptionError(
        f"Reference DSP {reference} indisponible dans la Price List active. "
        "Corrigez ou supprimez cette option avant de recalculer."
    )


def refresh_open_draft_options(conn, quote_id, *, check_only=False):
    """Reprice only DSP-backed included options; manual and protected data are untouched.

    check_only is used before the acceptance transition, where previously
    computed options must already agree with the active version. No commits.
    """
    if not is_open_draft(conn, quote_id):
        return
    columns = {r[1] for r in conn.execute("PRAGMA table_info(quote_services)")}
    if not {"option_reference", "option_catalog_source", "option_discount_code"}.issubset(columns):
        return
    catalog = catalog_sql(conn, quote_id)
    updates = []
    for row in conn.execute("""SELECT id, option_reference, option_catalog_source,
        option_discount_code, unit_price, service_name, source_excel
        FROM quote_services WHERE quote_id=? AND service_group='Options' AND included=1""", (quote_id,)):
        reference = _norm(row["option_reference"])
        if not reference:
            if _norm(row["option_catalog_source"]):
                raise _obsolete("(vide)")
            continue
        # A manual option outside the DSP catalog is still supported. Do not
        # transform a previously manual price into a catalog price silently.
        catalog_backed = bool(_norm(row["option_catalog_source"]))
        item = _catalog_item(conn, catalog, reference)
        if not item:
            if catalog_backed or _known_catalog_reference(conn, reference):
                raise _obsolete(reference)
            continue
        if not catalog_backed:
            # Genuine manual rows remain manual. A known DSP reference must
            # be refreshed explicitly from Options before acceptance/recalc.
            raise CatalogOptionError(f"Reference DSP {reference}: actualisez les options avant le recalcul.")
        values = (item["description"] or "", float(item["price_excl_vat"]),
                  item["discount_code"] or "", item["source_file"] or "DSP price")
        old = (row["service_name"] or "", float(row["unit_price"] or 0),
               row["option_discount_code"] or "", row["option_catalog_source"] or "")
        if old != values:
            if check_only:
                raise CatalogOptionError(f"Reference DSP {reference}: actualisez et recalculez les options avec la Price List active avant de changer le statut.")
            updates.append((*values, row["id"], quote_id))
    # Validate all rows before touching any row. The same pricing formula in
    # apply_pricing will recompute calculated_price afterwards.
    if updates:
        conn.executemany("""UPDATE quote_services SET service_name=?, unit_price=?,
            option_discount_code=?, option_catalog_source=?, source_excel=''
            WHERE id=? AND quote_id=?""", updates)


def ensure_option_schema():
    with get_connection() as conn:
        for sql in [
            "ALTER TABLE quote_services ADD COLUMN option_reference TEXT",
            "ALTER TABLE quote_services ADD COLUMN option_discount_code TEXT",
            "ALTER TABLE quote_services ADD COLUMN option_catalog_source TEXT",
        ]:
            try:
                conn.execute(sql)
            except Exception:
                pass

        conn.commit()


def _get_quote_labour_rate(conn, quote_id):
    row = conn.execute(
        "SELECT labour_rate FROM quotes WHERE id = ?",
        (quote_id,),
    ).fetchone()

    if not row:
        return 0.0

    return _to_float(row["labour_rate"], 0.0)


def _get_travel_fee(conn, quote_id):
    quote = conn.execute(
        """
        SELECT company_id
        FROM quotes
        WHERE id = ?
        """,
        (quote_id,),
    ).fetchone()

    company_id = (
        quote["company_id"]
        if quote
        else None
    )

    row = None

    if company_id is not None:
        row = conn.execute(
            """
            SELECT value
            FROM company_dealer_settings
            WHERE company_id = ?
              AND key = 'travel_fee_fixed'
            """,
            (company_id,),
        ).fetchone()

    if not row:
        row = conn.execute(
            """
            SELECT value
            FROM dealer_settings
            WHERE key = 'travel_fee_fixed'
            """
        ).fetchone()

    if not row:
        return 0.0

    return _to_float(
        row["value"],
        0.0,
    )


def calculate_option_price(labour_rate, travel_fee, work_time_hours, quantity, unit_price, fixed_price, extra_travel):
    qty = _to_float(quantity, 1.0)
    if qty == 0:
        qty = 1.0

    total = 0.0
    total += _to_float(work_time_hours) * _to_float(labour_rate)
    total += qty * _to_float(unit_price)
    total += _to_float(fixed_price)

    # Les déplacements sont désormais calculés globalement au niveau du devis.
    return round(total, 2)


def get_quote_options(quote_id):
    ensure_option_schema()

    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM quote_services
            WHERE quote_id = ?
              AND service_group = 'Options'
            ORDER BY id
            """,
            (quote_id,),
        ).fetchall()

    return rows


def add_option_line(quote_id):
    ensure_option_schema()

    with get_connection() as conn:
        count = conn.execute(
            """
            SELECT COUNT(*)
            FROM quote_services
            WHERE quote_id = ?
              AND service_group = 'Options'
            """,
            (quote_id,),
        ).fetchone()[0]

        technical_id = f"OPT-{count + 1:03d}"

        conn.execute(
            """
            INSERT INTO quote_services (
                quote_id,
                service_id,
                service_group,
                service_name,
                source_excel,
                included,
                work_time_hours,
                quantity,
                unit_price,
                fixed_price,
                extra_travel,
                calculated_price,
                notes,
                option_reference,
                option_discount_code,
                option_catalog_source
            )
            VALUES (?, ?, 'Options', '', 'DSP price', 1, 0, 1, 0, 0, 'Exclude', 0, '', '', '', '')
            """,
            (quote_id, technical_id),
        )

        conn.commit()


def delete_option_line(quote_id, option_id):
    ensure_option_schema()

    with get_connection() as conn:
        conn.execute(
            """
            DELETE FROM quote_services
            WHERE quote_id = ?
              AND id = ?
              AND service_group = 'Options'
            """,
            (quote_id, option_id),
        )
        conn.commit()

    recalculate_quote_outputs(quote_id)


def update_options_from_form(quote_id, form_data):
    ensure_option_schema()

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        draft = is_open_draft(conn, quote_id)
        catalog = catalog_sql(conn, quote_id)
        labour_rate = _get_quote_labour_rate(conn, quote_id)
        travel_fee = _get_travel_fee(
            conn,
            quote_id,
        )

        rows = conn.execute(
            """
            SELECT id, service_id, option_reference, option_catalog_source
            FROM quote_services
            WHERE quote_id = ?
              AND service_group = 'Options'
            ORDER BY id
            """,
            (quote_id,),
        ).fetchall()

        for row in rows:
            option_id = row["id"]
            technical_service_id = row["service_id"]

            included = 1 if str(form_data.get(f"included_{option_id}", "")).lower() in ("on", "1", "true", "yes") else 0

            reference = _norm(form_data.get(f"option_reference_{option_id}", ""))
            quantity = _to_float(form_data.get(f"quantity_{option_id}", 1), 1.0)
            if quantity == 0:
                quantity = 1.0

            work_time_hours = _to_float(form_data.get(f"work_time_hours_{option_id}", 0), 0.0)
            extra_travel = _norm(form_data.get(f"extra_travel_{option_id}", "Exclude")) or "Exclude"
            notes = _norm(form_data.get(f"notes_{option_id}", ""))

            catalog_row = _catalog_item(conn, catalog, reference)
            if draft and not catalog_row:
                previous_dsp = bool(_norm(row["option_catalog_source"]))
                if previous_dsp or _known_catalog_reference(conn, reference):
                    raise _obsolete(reference or _norm(row["option_reference"]))

            if catalog_row:
                designation = catalog_row["description"] or ""
                unit_price = _to_float(catalog_row["price_excl_vat"], 0.0)
                discount_code = catalog_row["discount_code"] or ""
                catalog_source = catalog_row["source_file"] or "DSP price"
                source_excel = ""
            else:
                designation = _norm(form_data.get(f"service_name_{option_id}", ""))
                unit_price = _to_float(form_data.get(f"unit_price_{option_id}", 0), 0.0)
                discount_code = _norm(form_data.get(f"option_discount_code_{option_id}", ""))
                catalog_source = ""
                source_excel = "Manuel"

            fixed_price = _to_float(form_data.get(f"fixed_price_{option_id}", 0), 0.0)

            calculated_price = calculate_option_price(
                labour_rate=labour_rate,
                travel_fee=travel_fee,
                work_time_hours=work_time_hours,
                quantity=quantity,
                unit_price=unit_price,
                fixed_price=fixed_price,
                extra_travel=extra_travel,
            )

            # Ce qui doit apparaître dans la colonne Service de la liste.
            # OPT-xxx reste seulement provisoire avant actualisation.
            display_service_id = reference or technical_service_id

            # On garde service_id technique OPT-xxx pour éviter les conflits UNIQUE.
            # La vraie référence pièce/service est option_reference.
            conn.execute(
                """
                UPDATE quote_services
                SET
                    service_id = ?,
                    included = ?,
                    service_name = ?,
                    source_excel = ?,
                    option_reference = ?,
                    option_discount_code = ?,
                    option_catalog_source = ?,
                    work_time_hours = ?,
                    quantity = ?,
                    unit_price = ?,
                    fixed_price = ?,
                    extra_travel = ?,
                    calculated_price = ?,
                    notes = ?
                WHERE id = ?
                  AND quote_id = ?
                  AND service_group = 'Options'
                """,
                (
                    display_service_id,
                    included,
                    designation,
                    source_excel,
                    reference,
                    discount_code,
                    catalog_source,
                    work_time_hours,
                    quantity,
                    unit_price,
                    fixed_price,
                    extra_travel,
                    calculated_price,
                    notes,
                    option_id,
                    quote_id,
                ),
            )

        conn.commit()

    recalculate_quote_outputs(quote_id)


def recalculate_quote_outputs(quote_id):
    from apply_pricing import apply_pricing
    from export_quote_html import export_quote_html
    from export_quote_pdf import export_quote_pdf

    apply_pricing(quote_id)
    export_quote_html(quote_id)
    export_quote_pdf(quote_id)


def format_money(value):
    try:
        return f"{float(value):,.2f}".replace(",", " ").replace(".", ",")
    except Exception:
        return "0,00"
