import sys
import json
from pathlib import Path

from database import get_connection, init_db
from final_parts import build_final_parts
from settings import get_settings_dict
from pdf_detail_marker import detail_marker_drawing


try:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate,
        Paragraph,
        Spacer,
        Table,
        TableStyle,
        PageBreak,
        Image,
    )
except ImportError:
    print("Module manquant : reportlab")
    print("Installe-le avec : pip install reportlab")
    raise SystemExit(1)


BASE_DIR = Path(__file__).resolve().parents[2]
EXPORT_DIR = BASE_DIR / "data" / "exports"
LOGO_DIR = BASE_DIR / "storage" / "logos"


def get_company_branding(quote):
    company_id = quote["company_id"] if "company_id" in quote.keys() else None

    empty = {
        "company_name": "Société",
        "display_name": None,
        "legal_name": None,
        "address_line1": None,
        "address_line2": None,
        "postal_code": None,
        "city": None,
        "country": None,
        "phone": None,
        "email": None,
        "website": None,
        "siret": None,
        "vat_number": None,
        "logo_path": None,
    }

    if not company_id:
        return empty

    with get_connection() as conn:
        company = conn.execute(
            """
            SELECT name, display_name, legal_name, address_line1, address_line2,
                   postal_code, city, country, phone, email, website,
                   siret, vat_number, logo_filename
            FROM companies
            WHERE id = ?
            """,
            (company_id,),
        ).fetchone()

    if company is None:
        empty["company_name"] = f"Société ID {company_id}"
        return empty

    display_name = company["display_name"] or company["name"] or f"Société ID {company_id}"

    logo_path = None
    logo_filename = company["logo_filename"]
    if logo_filename:
        candidate = LOGO_DIR / logo_filename
        if candidate.exists():
            logo_path = candidate

    return {
        "company_name": company["name"] or display_name,
        "display_name": display_name,
        "legal_name": company["legal_name"],
        "address_line1": company["address_line1"],
        "address_line2": company["address_line2"],
        "postal_code": company["postal_code"],
        "city": company["city"],
        "country": company["country"],
        "phone": company["phone"],
        "email": company["email"],
        "website": company["website"],
        "siret": company["siret"],
        "vat_number": company["vat_number"],
        "logo_path": logo_path,
    }


def company_identity_html(branding):
    lines = []

    legal_name = branding.get("legal_name")
    display_name = branding.get("display_name") or branding.get("company_name") or "Société"

    if legal_name and legal_name != display_name:
        lines.append(f"<b>{legal_name}</b>")
    else:
        lines.append(f"<b>{display_name}</b>")

    for key in ["address_line1", "address_line2"]:
        value = branding.get(key)
        if value:
            lines.append(str(value))

    postal_city = " ".join(
        str(v) for v in [branding.get("postal_code"), branding.get("city")]
        if v
    ).strip()
    if postal_city:
        lines.append(postal_city)

    if branding.get("country"):
        lines.append(str(branding["country"]))

    contacts = []
    if branding.get("phone"):
        contacts.append(f"Tél. {branding['phone']}")
    if branding.get("email"):
        contacts.append(str(branding["email"]))
    if contacts:
        lines.append(" - ".join(contacts))

    if branding.get("website"):
        lines.append(str(branding["website"]))

    legal = []
    if branding.get("siret"):
        legal.append(f"SIRET : {branding['siret']}")
    if branding.get("vat_number"):
        legal.append(f"TVA : {branding['vat_number']}")
    if legal:
        lines.append(" - ".join(legal))

    return "<br/>".join(lines)

def money(value, currency="EUR"):
    if value is None:
        return "-"
    return f"{value:,.2f} {currency}".replace(",", " ").replace(".", ",")


def number(value, suffix=""):
    if value is None:
        return "-"
    if isinstance(value, float):
        text = f"{value:,.2f}".replace(",", " ").replace(".", ",")
    else:
        text = str(value)
    return f"{text}{suffix}"


def get_quote_data(quote_id: int):
    init_db()

    with get_connection() as conn:
        quote = conn.execute(
            """
            SELECT *
            FROM quotes
            WHERE id = ?
            """,
            (quote_id,),
        ).fetchone()

        if quote is None:
            return None, [], [], {}, []

        lines = conn.execute(
            """
            SELECT *
            FROM quote_lines
            WHERE quote_id = ?
            ORDER BY id
            """,
            (quote_id,),
        ).fetchall()

        interventions = conn.execute(
            """
            SELECT *
            FROM interventions
            WHERE quote_id = ?
            ORDER BY intervention_date, id
            """,
            (quote_id,),
        ).fetchall()

        services = []
        try:
            services = conn.execute(
                """
                SELECT *
                FROM quote_services
                WHERE quote_id = ? AND included = 1
                ORDER BY service_id
                """,
                (quote_id,),
            ).fetchall()
        except Exception:
            services = []

        frozen = quote["status"] == "accepted" or bool(conn.execute(
            """SELECT 1 FROM contracts WHERE quote_id=? AND company_id=?
               AND COALESCE(status,'') <> 'draft' LIMIT 1""",
            (quote_id, quote["company_id"]),
        ).fetchone())

    company_id = (
        int(quote["company_id"])
        if quote["company_id"] is not None
        else None
    )

    if frozen:
        # Never present current dealer settings as historical applied rates.
        try:
            trace = json.loads(quote["pricing_trace_json"] or "{}")
            if not isinstance(trace, dict):
                trace = {}
        except (KeyError, IndexError, ValueError, TypeError):
            trace = {}
        labour = trace.get("labour")
        fees = trace.get("fees")
        labour = labour if isinstance(labour, dict) else {}
        fees = fees if isinstance(fees, dict) else {}
        settings_dict = {
            "labour_margin_percent": labour.get("margin_percent"),
            "admin_fee_percent": fees.get("admin_percent"),
            "logistics_fee_percent": fees.get("logistics_percent"),
            "travel_price_per_km": fees.get("travel_price_per_km"),
            "travel_hourly_rate": fees.get("travel_hourly_rate"),
            "equipment_moved_percent": fees.get("equipment_moved_percent"),
        }
    else:
        settings_dict = get_settings_dict(company_id)

    return (
        quote,
        lines,
        interventions,
        settings_dict,
        services,
    )


def footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#667085"))
    canvas.drawString(18 * mm, 12 * mm, "Dealer Quote Manager - rapport interne dealer")
    canvas.drawRightString(192 * mm, 12 * mm, f"Page {doc.page}")
    canvas.restoreState()



def row_value(row, key, default=None):
    try:
        if key in row.keys():
            return row[key]
    except Exception:
        pass
    return default


def to_float(value, default=0.0):
    try:
        return float(value or 0)
    except Exception:
        return default


def get_line_catalog_total(line):
    total_price = to_float(row_value(line, "total_price", 0))
    quantity = to_float(row_value(line, "quantity", 0))
    unit_price = to_float(row_value(line, "unit_price", 0))

    if total_price > 0:
        return total_price

    if quantity > 0 and unit_price > 0:
        return quantity * unit_price

    return 0.0


def build_parts_dc_analysis(lines):
    catalog_total = 0.0
    dealer_total = 0.0
    customer_total = 0.0
    dc_lines = 0
    no_dc_lines = 0

    for line in lines:
        line_total = get_line_catalog_total(line)
        if line_total <= 0:
            continue

        discount_code = str(row_value(line, "discount_code", "") or "").strip()

        dealer_net = to_float(row_value(line, "dealer_net_total", 0))
        customer_price = to_float(row_value(line, "customer_price_total", 0))

        if dealer_net <= 0:
            dealer_net = line_total

        if customer_price <= 0:
            customer_price = line_total

        catalog_total += line_total
        dealer_total += dealer_net
        customer_total += customer_price

        if discount_code:
            dc_lines += 1
        else:
            no_dc_lines += 1

    margin_amount = customer_total - dealer_total
    margin_percent = (margin_amount / customer_total * 100) if customer_total else 0.0

    return {
        "catalog_total": catalog_total,
        "dealer_total": dealer_total,
        "customer_total": customer_total,
        "margin_amount": margin_amount,
        "margin_percent": margin_percent,
        "dc_lines": dc_lines,
        "no_dc_lines": no_dc_lines,
    }


def add_kv_table(story, rows, col_widths=None):
    if col_widths is None:
        col_widths = [42 * mm, 58 * mm, 42 * mm, 58 * mm]

    table = Table(rows, colWidths=col_widths)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FCFCFB")),
                ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#E5E7EB")),
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#1F2933")),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(table)
    story.append(Spacer(1, 8))


def build_logo_block(quote):
    branding = get_company_branding(quote)
    company_name = branding.get("display_name") or branding.get("company_name") or "Société"
    logo_path = branding.get("logo_path")

    if not logo_path:
        return Paragraph(f"<b>{company_name}</b>", ParagraphStyle(
            name="LogoFallback",
            fontName="Helvetica-Bold",
            fontSize=16,
            leading=18,
            textColor=colors.HexColor("#102033"),
        ))

    try:
        logo = Image(str(logo_path))
        max_width = 42 * mm
        max_height = 22 * mm

        width, height = logo.imageWidth, logo.imageHeight
        scale = min(max_width / width, max_height / height)
        logo.drawWidth = width * scale
        logo.drawHeight = height * scale
        return logo
    except Exception:
        return Paragraph(f"<b>{company_name}</b>", ParagraphStyle(
            name="LogoFallbackError",
            fontName="Helvetica-Bold",
            fontSize=16,
            leading=18,
            textColor=colors.HexColor("#102033"),
        ))


def build_company_identity_block(quote):
    branding = get_company_branding(quote)
    return [
        build_logo_block(quote),
        Spacer(1, 4),
        Paragraph(company_identity_html(branding), ParagraphStyle(
            name="CompanyIdentity",
            fontName="Helvetica",
            fontSize=7.5,
            leading=9,
            textColor=colors.HexColor("#374151"),
        )),
    ]


def safe_float(value, default=0.0):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return float(default)


def load_imported_quote_raw(quote):
    try:
        quote_keys = quote.keys()
    except Exception:
        quote_keys = []

    if (
        "import_id" not in quote_keys
        or quote["import_id"] is None
    ):
        return None

    try:
        import json as _import_json

        with get_connection() as conn:
            import_row = conn.execute(
                """
                SELECT raw_json
                FROM imports
                WHERE id = ?
                """,
                (quote["import_id"],),
            ).fetchone()

        if not import_row or not import_row["raw_json"]:
            return None

        return _import_json.loads(
            import_row["raw_json"]
        )

    except Exception:
        return None


def build_planned_engine_hours_by_intervention(
    quote,
    interventions,
    raw_import=None,
):
    """
    Recale uniquement le compteur affiche dans le planning.

    Les interventions et toutes les donnees de maintenance
    restent celles du fichier Excel importe.

    None comme valeur de compteur signifie que le compteur reel
    de la machine n'a pas encore ete renseigne.
    """
    try:
        quote_keys = quote.keys()
    except Exception:
        quote_keys = []

    if (
        "import_id" not in quote_keys
        or quote["import_id"] is None
    ):
        return None

    if "current_engine_hours" not in quote_keys:
        return None

    current_engine_hours = quote["current_engine_hours"]

    if current_engine_hours is None:
        return {
            intervention["id"]: None
            for intervention in interventions
        }

    try:
        if raw_import is None:
            raw_import = load_imported_quote_raw(
                quote
            )

        if raw_import is None:
            return None

        calculation_basis = (
            raw_import.get("calculation_basis")
            or {}
        )

        maintenance_total_hours = safe_float(
            calculation_basis.get(
                "total_calculation_hours",
                0,
            )
        )

        source_hours_values = [
            float(
                intervention["engine_hours"]
                or 0
            )
            for intervention in interventions
        ]

        if (
            maintenance_total_hours <= 0
            or not source_hours_values
        ):
            return None

        # Origine arithmetique servant uniquement a convertir
        # les paliers Excel en ecarts de maintenance.
        # Ce n'est PAS un compteur moteur importe.
        schedule_origin = (
            max(source_hours_values)
            - maintenance_total_hours
        )

        real_meter = max(
            0.0,
            float(current_engine_hours),
        )

        planned_by_id = {}

        for intervention in interventions:
            source_hours = float(
                intervention["engine_hours"]
                or 0
            )

            maintenance_offset = (
                source_hours
                - schedule_origin
            )

            if maintenance_offset < -0.01:
                continue

            if (
                maintenance_offset
                > maintenance_total_hours + 0.01
            ):
                continue

            planned_by_id[intervention["id"]] = (
                real_meter
                + maintenance_offset
            )

        return planned_by_id

    except Exception:
        # Anciennes donnees / anciens imports :
        # conserver le comportement historique.
        return None


def exported_engine_hours(
    intervention,
    planned_by_id,
):
    if planned_by_id is None:
        return intervention["engine_hours"]

    return planned_by_id.get(
        intervention["id"]
    )


def build_pdf(quote, lines, interventions, settings, services, output_path: Path):
    currency = quote["currency"] or "EUR"

    # Le detail visuel utilise les elements finaux.
    final_lines = build_final_parts(quote, lines)

    # L'analyse DC historique reste basee sur les lignes source :
    # fluid_total est deja comptabilise separement par le moteur.
    parts_dc = build_parts_dc_analysis(lines)

    technical_total_hours = safe_float(
        quote["total_hours"]
    )
    technical_hours_per_year = safe_float(
        quote["hours_per_year"]
    )

    raw_import = load_imported_quote_raw(quote)
    uses_imported_total_hours = False

    if raw_import is not None:
        calculation_basis = (
            raw_import.get("calculation_basis")
            or {}
        )

        source_total_hours = safe_float(
            calculation_basis.get(
                "total_calculation_hours",
                0,
            )
        )

        source_hours_per_year = safe_float(
            calculation_basis.get(
                "op_hours_per_year",
                0,
            )
        )

        if source_total_hours > 0:
            technical_total_hours = (
                source_total_hours
            )
            uses_imported_total_hours = True

        if source_hours_per_year > 0:
            technical_hours_per_year = (
                source_hours_per_year
            )

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
    )

    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="TitleBlue",
            parent=styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=21,
            leading=25,
            textColor=colors.HexColor("#102033"),
            spaceAfter=8,
        )
    )
    styles.add(
        ParagraphStyle(
            name="Section",
            parent=styles["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=13,
            leading=16,
            textColor=colors.HexColor("#102033"),
            spaceBefore=14,
            spaceAfter=7,
        )
    )
    styles.add(
        ParagraphStyle(
            name="Small",
            parent=styles["Normal"],
            fontName="Helvetica",
            fontSize=8,
            leading=10,
            textColor=colors.HexColor("#667085"),
        )
    )
    styles.add(
        ParagraphStyle(
            name="RightSmall",
            parent=styles["Small"],
            alignment=TA_RIGHT,
        )
    )

    story = []

    title_table = Table(
        [
            [
                build_company_identity_block(quote),
                Paragraph("Rapport dealer interne", styles["TitleBlue"]),
                Paragraph(f"Devis ID {quote['id']}<br/>Statut : {quote['status']}<br/>{quote['created_at']}", styles["RightSmall"]),
            ]
        ],
        colWidths=[45 * mm, 75 * mm, 58 * mm],
    )
    title_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#D8C38A")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                ("LEFTPADDING", (0, 0), (0, 0), 0),
                ("RIGHTPADDING", (0, 0), (0, 0), 8),
            ]
        )
    )
    story.append(title_table)
    story.append(Spacer(1, 8))
    story.append(Paragraph("<b>INTERNE DEALER - NE PAS ENVOYER AU CLIENT</b>", styles["Section"]))
    story.append(Spacer(1, 6))

    story.append(Paragraph("Informations moteur", styles["Section"]))
    add_kv_table(
        story,
        [
            ["Client", quote["customer_name"] or "-", "Designation", quote["product_designation"] or "-"],
            ["Numero de serie", quote["engine_serial_number"] or "-", "Produit", quote["product_name"] or "-"],
            ["Pays", quote["country"] or "-", "Devise", currency],
            ["Heures contrat", number(technical_total_hours, " h"), "Heures par an", number(technical_hours_per_year, " h")],
            ["Taux horaire input", money(quote["labour_rate"], currency) + "/h" if quote["labour_rate"] is not None else "-", "", ""],
        ],
    )

    total_cost = quote["total_cost"] or 0
    selling_total = quote["selling_total"] or 0
    total_hours = technical_total_hours

    cost_per_hour = (
        total_cost / total_hours
        if total_hours
        else None
    )

    selling_per_hour = quote["selling_per_hour"]

    if uses_imported_total_hours and total_hours:
        selling_per_hour = (
            selling_total / total_hours
        )

    margin_amount = selling_total - total_cost
    margin_percent = (margin_amount / total_cost * 100) if total_cost else None
    margin_percent_txt = f"{margin_percent:.2f} %" if margin_percent is not None else "-"

    story.append(Paragraph("Synthese financiere", styles["Section"]))
    add_kv_table(
        story,
        [
            ["Cout brut importe", money(quote["total_cost"], currency), "Prix client", money(quote["selling_total"], currency)],
            ["Cout importe / h", money(cost_per_hour, currency) + "/h", "Prix client / h", money(selling_per_hour, currency) + "/h"],
            ["Marge", money(margin_amount, currency), "Taux de marge", margin_percent_txt],
            ["Prix mensuel", money(quote["selling_monthly"], currency), "Services inclus", str(len(services))],
            ["Pieces", money(quote["total_parts"], currency), "Main d'oeuvre", money(quote["total_labour"], currency)],
            ["Misc", money(quote["total_misc"], currency), "Total huile + coolant", money(row_value(quote, "fluid_total", 0), currency)],
        ],
    )


    story.append(Paragraph("Analyse pieces / remises DC", styles["Section"]))
    add_kv_table(
        story,
        [
            ["Total pieces catalogue", money(parts_dc["catalog_total"], currency), "Cout achat dealer pieces", money(parts_dc["dealer_total"], currency)],
            ["Prix vente client pieces", money(parts_dc["customer_total"], currency), "Marge reelle pieces", money(parts_dc["margin_amount"], currency)],
            ["Taux marge pieces", number(parts_dc["margin_percent"], " %"), "Lignes avec DC", str(parts_dc["dc_lines"])],
            ["Lignes sans DC", str(parts_dc["no_dc_lines"]), "Regle", "Sans DC = conserve catalogue"],
        ],
    )

    if services:
        story.append(Paragraph("Services additionnels inclus", styles["Section"]))
        service_data = [["ID", "Service", "Temps", "Qte", "Prix fixe", "Total"]]
        for service in services:
            service_data.append(
                [
                    service["service_id"] or "",
                    service["service_name"] or "",
                    number(service["work_time_hours"], " h"),
                    number(service["quantity"]),
                    money(service["fixed_price"], currency),
                    money(service["calculated_price"], currency),
                ]
            )

        service_table = Table(service_data, colWidths=[18 * mm, 74 * mm, 22 * mm, 18 * mm, 28 * mm, 28 * mm], repeatRows=1)
        service_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#102033")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#E5E7EB")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAFAFA")]),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(service_table)

    story.append(Paragraph("Parametres dealer appliques", styles["Section"]))
    def setting_label(key, unit):
        value = settings.get(key, 0)
        return "Non trace" if value is None else f"{value} {unit}"

    settings_rows = [
        ["Calcul pieces", "Remises DC par famille", "Marge main d'oeuvre", setting_label("labour_margin_percent", "%")],
        ["Frais admin", setting_label("admin_fee_percent", "%"), "Frais logistique", setting_label("logistics_fee_percent", "%")],
        ["Tarif kilometrique", setting_label("travel_price_per_km", "EUR/km"), "Taux horaire trajet", setting_label("travel_hourly_rate", "EUR/h")],
        ["Majoration materiel deplace", setting_label("equipment_moved_percent", "%"), "Indexations", "Annuel/cumulatif"],
    ]
    add_kv_table(story, settings_rows)

    story.append(Paragraph("Planning des interventions", styles["Section"]))

    intervention_data = [["Date", "Heures", "Pieces", "M.O.", "Misc", "Total"]]
    planned_engine_hours_by_id = (
        build_planned_engine_hours_by_intervention(
            quote,
            interventions,
            raw_import=raw_import,
        )
    )

    for intervention in interventions:
        intervention_data.append(
            [
                intervention["intervention_date"] or "",
                (
                    number(
                        exported_engine_hours(
                            intervention,
                            planned_engine_hours_by_id,
                        ),
                        " h",
                    )
                    if exported_engine_hours(
                        intervention,
                        planned_engine_hours_by_id,
                    ) is not None
                    else "-"
                ),
                money(intervention["parts_cost"], currency),
                money(intervention["labour_cost"], currency),
                money(intervention["misc_cost"], currency),
                money(intervention["total_cost"], currency),
            ]
        )

    if len(intervention_data) == 1:
        intervention_data.append(["-", "-", "-", "-", "-", "-"])

    table = Table(intervention_data, colWidths=[28 * mm, 26 * mm, 32 * mm, 28 * mm, 24 * mm, 34 * mm], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#102033")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#E5E7EB")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAFAFA")]),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(table)

    story.append(PageBreak())
    story.append(Paragraph("Détail final des éléments inclus", styles["Section"]))
    story.append(Spacer(1, 6))

    line_data = [["Groupe", "Description", "Type", "Reference", "Qte", "PU", "Total"]]
    max_lines = 120
    for line in final_lines[:max_lines]:
        line_data.append(
            [
                str(line["component"] or ""),
                str(line["description"] or ""),
                detail_marker_drawing(line),
                str(line["part_number"] or ""),
                number(line["quantity"]),
                money(line["unit_price"], currency),
                money(line["total_price"], currency),
            ]
        )

    if len(final_lines) > max_lines:
        line_data.append(["...", f"Affichage limite aux {max_lines} premieres lignes sur {len(final_lines)}", "", "", "", "", ""])

    if len(line_data) == 1:
        line_data.append(["-", "-", "-", "-", "-", "-", "-"])

    line_table = Table(
        line_data,
        colWidths=[
            24 * mm,
            46 * mm,
            10 * mm,
            28 * mm,
            16 * mm,
            27 * mm,
            27 * mm,
        ],
        repeatRows=1,
    )
    line_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#102033")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 7),
                ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#E5E7EB")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (2, 0), (2, -1), "CENTER"),
                ("VALIGN", (2, 1), (2, -1), "MIDDLE"),
                ("ALIGN", (4, 1), (-1, -1), "RIGHT"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAFAFA")]),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(line_table)

    doc.build(story, onFirstPage=footer, onLaterPages=footer)


def export_quote_dealer_pdf(quote_id: int):
    quote, lines, interventions, settings, services = get_quote_data(quote_id)

    if quote is None:
        print(f"Devis introuvable : ID {quote_id}")
        return None

    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = EXPORT_DIR / f"quote_{quote_id}_dealer.pdf"

    build_pdf(quote, lines, interventions, settings, services, output_path)

    print(f"Export PDF dealer cree : {output_path}")
    print(f"Devis ID {quote_id}")
    print(f"Moteur : {quote['product_designation']} / SN {quote['engine_serial_number']}")
    print(f"Prix client : {money(quote['selling_total'], quote['currency'] or 'EUR')}")

    branding = get_company_branding(quote)
    logo_path = branding.get("logo_path")
    company_name = branding.get("display_name") or branding.get("company_name")
    if logo_path:
        print(f"Logo société utilisé : {logo_path}")
    else:
        print(f"Aucun logo société trouvé. Fallback texte : {company_name}")

    return output_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage : python backend/app/export_quote_dealer_pdf.py 1")
        raise SystemExit(1)

    export_quote_dealer_pdf(int(sys.argv[1]))
