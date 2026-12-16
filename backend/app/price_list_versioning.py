"""Versioned DSP catalog, explicit migration. No pricing formulas."""
import hashlib
import json
import math

COLUMNS = ("part_no", "check_digit", "description", "price_excl_vat", "discount_code",
           "unit", "product_group", "function_group", "statistic_no", "weight", "country_of_origin",
           "source_file", "updated_at")
COLS = ", ".join(COLUMNS)
ITEM_COLUMNS = COLUMNS[:-2]


def active_version(conn):
    row = conn.execute("SELECT id FROM price_list_versions WHERE is_active=1").fetchone()
    if row is None:
        raise RuntimeError("Aucune Price List active; migration requise")
    return int(row[0])


def version_for_quote(conn, quote_id=None):
    if quote_id is None:
        return active_version(conn)
    row = conn.execute("""SELECT status, price_list_version_id,
        EXISTS(SELECT 1 FROM contracts c WHERE c.quote_id=q.id AND COALESCE(c.status,'') <> 'draft')
        FROM quotes q WHERE q.id=?""", (quote_id,)).fetchone()
    if row is None:
        raise RuntimeError("Devis introuvable")
    if row[0] == "draft" and not row[2]:
        return active_version(conn)
    if row[1] is None:
        raise RuntimeError("Version historique non attribuee: devis " + str(quote_id))
    return int(row[1])


def catalog_sql(conn, quote_id=None):
    """Only SQL identifier/constant from trusted database, never from user input."""
    version = version_for_quote(conn, quote_id)
    return f"(SELECT {COLS} FROM price_list_items WHERE version_id={version})"


def initialize(conn, legacy_db, legacy_source, expected_count):
    """Initialize on a copied database from a verified independent 2026 snapshot.
    The calling connection must own the transaction; no commits here."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='price_list_versions'").fetchone():
        raise RuntimeError("Versionnement deja initialise")
    old_cols = tuple(r[1] for r in legacy_db.execute("PRAGMA table_info(price_catalog)"))
    if old_cols != COLUMNS:
        raise RuntimeError("Structure catalogue historique inattendue")
    rows = legacy_db.execute(f"SELECT {COLS} FROM price_catalog ORDER BY part_no").fetchall()
    if len(rows) != expected_count or any(r[11] != legacy_source for r in rows):
        raise RuntimeError("Catalogue historique incomplet ou mixte")
    # Refuse assigning an unverified historical baseline to a new/changed protected quote.
    ids = {r[0] for r in conn.execute("""SELECT id FROM quotes q
        WHERE COALESCE(status,'') <> 'draft' OR EXISTS(SELECT 1 FROM contracts c WHERE c.quote_id=q.id AND COALESCE(c.status,'') <> 'draft')""")}
    old_protected = {r[0] for r in legacy_db.execute("""SELECT id FROM quotes q
        WHERE COALESCE(status,'') <> 'draft' OR EXISTS(SELECT 1 FROM contracts c WHERE c.quote_id=q.id AND COALESCE(c.status,'') <> 'draft')""")}
    if not ids.issubset(old_protected):
        raise RuntimeError("Devis proteges nouveaux depuis sauvegarde: traitement manuel requis")
    for qid in ids:
        before = legacy_db.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()
        now = conn.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()
        if tuple(before) != tuple(now):
            raise RuntimeError(f"Devis protege {qid} modifie depuis sauvegarde: verifier son tarif")
    conn.execute("""CREATE TABLE price_list_versions (
        id INTEGER PRIMARY KEY, source_file TEXT NOT NULL, content_hash TEXT NOT NULL,
        imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        is_active INTEGER NOT NULL DEFAULT 0 CHECK(is_active IN (0,1)))""")
    conn.execute("""CREATE UNIQUE INDEX idx_one_active_price_list ON price_list_versions(is_active)
        WHERE is_active=1""")
    conn.execute("""CREATE TABLE price_list_items (
        version_id INTEGER NOT NULL REFERENCES price_list_versions(id),
        part_no TEXT NOT NULL, check_digit TEXT, description TEXT, price_excl_vat REAL,
        discount_code TEXT, unit TEXT, product_group TEXT, function_group TEXT,
        statistic_no TEXT, weight REAL, country_of_origin TEXT, source_file TEXT,
        updated_at TEXT, PRIMARY KEY(version_id,part_no))""")
    conn.execute("ALTER TABLE quotes ADD COLUMN price_list_version_id INTEGER REFERENCES price_list_versions(id)")
    version = _add_version(conn, legacy_source, rows)
    _activate(conn, version)
    conn.execute("""UPDATE quotes SET price_list_version_id=?
        WHERE COALESCE(status,'') <> 'draft' OR EXISTS(SELECT 1 FROM contracts c WHERE c.quote_id=quotes.id AND COALESCE(c.status,'') <> 'draft')""", (version,))
    # Draft/draft resolves dynamically. Only acceptance, archive or a non-draft
    # contract pins a version. A real contract remains protected even if its quote
    # has been reopened as a draft.
    conn.execute("""CREATE TRIGGER dqm_pin_quote_status AFTER UPDATE OF status ON quotes
        WHEN COALESCE(NEW.status,'') <> 'draft' AND OLD.status='draft'
        AND NOT EXISTS(SELECT 1 FROM contracts c WHERE c.quote_id=NEW.id AND COALESCE(c.status,'') <> 'draft')
        BEGIN UPDATE quotes SET price_list_version_id=(SELECT id FROM price_list_versions WHERE is_active=1)
        WHERE id=NEW.id; END""")
    conn.execute("""CREATE TRIGGER dqm_pin_quote_insert AFTER INSERT ON quotes
        WHEN COALESCE(NEW.status,'') <> 'draft'
        BEGIN UPDATE quotes SET price_list_version_id=(SELECT id FROM price_list_versions WHERE is_active=1)
        WHERE id=NEW.id; END""")
    conn.execute("""CREATE TRIGGER dqm_unpin_quote_draft AFTER UPDATE OF status ON quotes
        WHEN NEW.status='draft' AND NOT EXISTS(SELECT 1 FROM contracts c
        WHERE c.quote_id=NEW.id AND COALESCE(c.status,'') <> 'draft')
        BEGIN UPDATE quotes SET price_list_version_id=NULL WHERE id=NEW.id; END""")
    conn.execute("""CREATE TRIGGER dqm_pin_contract_insert AFTER INSERT ON contracts
        WHEN COALESCE(NEW.status,'') <> 'draft'
        BEGIN UPDATE quotes SET price_list_version_id=COALESCE(price_list_version_id,
        (SELECT id FROM price_list_versions WHERE is_active=1)) WHERE id=NEW.quote_id; END""")
    conn.execute("""CREATE TRIGGER dqm_pin_contract_status AFTER UPDATE OF status ON contracts
        WHEN COALESCE(NEW.status,'') <> 'draft'
        BEGIN UPDATE quotes SET price_list_version_id=COALESCE(price_list_version_id,
        (SELECT id FROM price_list_versions WHERE is_active=1)) WHERE id=NEW.quote_id; END""")
    conn.execute("""CREATE TRIGGER dqm_unpin_contract_draft AFTER UPDATE OF status ON contracts
        WHEN NEW.status='draft'
        BEGIN UPDATE quotes SET price_list_version_id=NULL WHERE id=NEW.quote_id AND status='draft'
        AND NOT EXISTS(SELECT 1 FROM contracts c WHERE c.quote_id=NEW.quote_id AND COALESCE(c.status,'') <> 'draft'); END""")
    conn.execute("""CREATE TRIGGER dqm_unpin_contract_delete AFTER DELETE ON contracts
        BEGIN UPDATE quotes SET price_list_version_id=NULL WHERE id=OLD.quote_id AND status='draft'
        AND NOT EXISTS(SELECT 1 FROM contracts c WHERE c.quote_id=OLD.quote_id AND COALESCE(c.status,'') <> 'draft'); END""")
    return version


def _digest(rows):
    # Hash only actual item fields, independent of source filenames / timestamps.
    return hashlib.sha256(json.dumps([list(r[:11]) for r in sorted(rows,key=lambda r:r[0])],
        ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf-8")).hexdigest()


def _add_version(conn, source, rows):
    if not rows or len({r[0] for r in rows}) != len(rows):
        raise RuntimeError("Catalogue vide ou references en double")
    if any(not r[0] or not r[2] or not r[4] or not math.isfinite(float(r[3])) or float(r[3])<=0 for r in rows):
        raise RuntimeError("Donnees catalogue invalides (reference, designation, prix ou code remise)")
    version = conn.execute("INSERT INTO price_list_versions(source_file,content_hash) VALUES(?,?)",
        (source,_digest(rows))).lastrowid
    conn.executemany(f"INSERT INTO price_list_items(version_id,{COLS}) VALUES({','.join('?'*14)})",
        [(version,*r) for r in rows])
    return int(version)


def _activate(conn, version):
    if not conn.execute("SELECT COUNT(*) FROM price_list_items WHERE version_id=?", (version,)).fetchone()[0]:
        raise RuntimeError("Version vide")
    conn.execute("UPDATE price_list_versions SET is_active=0 WHERE is_active=1")
    conn.execute("UPDATE price_list_versions SET is_active=1 WHERE id=?", (version,))
    # Legacy mirror is only the active price list. Archive items are untouched.
    conn.execute("DELETE FROM price_catalog")
    conn.execute(f"INSERT INTO price_catalog({COLS}) SELECT {COLS} FROM price_list_items WHERE version_id=?", (version,))
    assert conn.execute("SELECT COUNT(*) FROM price_catalog").fetchone()[0] == conn.execute(
        "SELECT COUNT(*) FROM price_list_items WHERE version_id=?", (version,)).fetchone()[0]


def import_new(conn, source, records):
    """Atomically archive and activate. Caller uses a single write transaction."""
    ts = conn.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
    rows = [(*r,ts) for r in records]
    current = active_version(conn)
    if rows and _digest(rows) == conn.execute("SELECT content_hash FROM price_list_versions WHERE id=?", (current,)).fetchone()[0]:
        return current
    version = _add_version(conn, source, rows)
    _activate(conn, version)
    return version
