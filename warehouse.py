"""Current casting inventory derived from lifecycle history."""

from decimal import Decimal, ROUND_HALF_UP

WAREHOUSE_STATUSES = {
    'formed': 'Zaformowane',
    'assembled': 'Formy zmontowane',
    'casted': 'Zalane',
    'cooling': 'W trakcie chłodzenia',
    'knockout': 'Wybite',
    'grinding': 'Oczyszczone',
    'qa_ok': 'Odebrane jakościowo — OK',
    'qa_nok': 'Odebrane jakościowo — NOK',
    'repair': 'W naprawie',
    'shipment': 'Wysłane',
}


def format_warehouse_tonnage(weight_kg):
    tons = Decimal(str(weight_kg)).scaleb(-3)
    return format(tons.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP), 'f').replace('.', ',')

# Select the latest history record before applying any status filter.
# Include every production_stage, so an unlisted latest event cannot expose an older stage.
WAREHOUSE_SERIALS = """
    SELECT MIN(id) AS serial_id, produkt_id, prefix, sn, MAX(mes_po_id) AS mes_po_id
    FROM lista_formowania_sn
    WHERE sn IS NOT NULL AND CASE %s
        WHEN 'qa_nok' THEN (canceled IS NULL OR canceled = '0')
        WHEN 'repair' THEN COALESCE(canceled, 0) <> 1
        WHEN 'formed' THEN COALESCE(canceled, 0) <> 1 AND COALESCE(param1, '0') = '0'
        WHEN 'cooling' THEN COALESCE(canceled, 0) <> 1 AND COALESCE(param1, '0') = '0'
        ELSE canceled = '0' END
    GROUP BY produkt_id, prefix, sn
"""

WAREHOUSE_GRINDING_CASTINGS = """
    SELECT g.id AS serial_id, g.item_id AS produkt_id, g.prefix, g.sn,
           s.mes_po_id, g.waga_zeliwa AS casting_weight, g.czas, g.operator
    FROM grinding g
    JOIN (
        SELECT MAX(id) AS id FROM grinding WHERE sn IS NOT NULL AND mode IN ('1', '2', '3')
        GROUP BY item_id, prefix, sn
    ) latest ON latest.id = g.id
    JOIN (""" + WAREHOUSE_SERIALS + """) s
        ON s.produkt_id = g.item_id AND s.prefix = g.prefix AND s.sn = g.sn
"""

WAREHOUSE_CTE = """
WITH history_heads AS (
    SELECT produkt_id, sn, prefix, MAX(id) AS event_id
    FROM lista_formowania_historia_v2 GROUP BY produkt_id, sn, prefix
), assigned_serials AS (""" + WAREHOUSE_SERIALS + """),
grinding_castings AS (""" + WAREHOUSE_GRINDING_CASTINGS + """), serials AS (
    SELECT assigned_serials.*, NULL AS casting_weight FROM assigned_serials WHERE %s <> 'grinding'
    UNION ALL
    SELECT serial_id, produkt_id, prefix, sn, mes_po_id, casting_weight
    FROM grinding_castings WHERE %s = 'grinding'
), casting_heads AS (
    SELECT s.serial_id, s.produkt_id AS form_id, s.prefix, s.sn, s.mes_po_id,
           MAX(hh.event_id) AS event_id
    FROM serials s
    JOIN history_heads hh ON hh.produkt_id = s.produkt_id
        AND ((hh.sn IS NULL AND (hh.prefix IS NULL OR hh.prefix = s.prefix))
             OR (hh.sn = s.sn AND hh.prefix = s.prefix))
    GROUP BY s.serial_id, s.produkt_id, s.prefix, s.sn, s.mes_po_id
), form_serials AS (
    SELECT produkt_id, MIN(serial_id) AS serial_id, COUNT(*) AS quantity,
           COUNT(casting_weight) AS weighed_quantity, SUM(casting_weight) AS recorded_weight
    FROM serials GROUP BY produkt_id
), inventory_heads AS (
    SELECT casting_heads.*, NULL AS form_stage
    FROM casting_heads WHERE %s NOT IN ('assembled', 'casted', 'knockout', 'grinding')
    UNION ALL
    SELECT s.serial_id, f.id AS form_id, s.prefix, s.sn, s.mes_po_id, NULL AS event_id,
           CASE WHEN %s IN ('knockout', 'grinding') THEN (
               SELECT h.production_stage FROM lista_formowania_historia_v2 h
               WHERE h.produkt_id = f.id ORDER BY h.id DESC LIMIT 1
           ) ELSE f.item_status END AS form_stage
    FROM lista_formowania_v2 f
    LEFT JOIN form_serials fs ON fs.produkt_id = f.id
    LEFT JOIN serials s ON s.serial_id = fs.serial_id
), current_events AS (
    SELECT ch.*, f.nazwa_produktu, f.alias, f.trail, f.repeated, p.customer,
           p.waga_zeliwa AS unit_weight_kg,
           CASE WHEN ch.event_id IS NULL THEN COALESCE(fs.quantity, 0) ELSE 1 END AS casting_quantity,
           CASE WHEN ch.event_id IS NULL AND ch.form_stage = 'grinding' THEN
                    CASE WHEN COALESCE(fs.quantity, 0) = COALESCE(fs.weighed_quantity, 0)
                         THEN COALESCE(fs.recorded_weight, 0)
                         ELSE COALESCE(fs.recorded_weight, 0) + (fs.quantity - fs.weighed_quantity) * p.waga_zeliwa END
                WHEN ch.event_id IS NULL AND ch.form_stage = 'knockout'
                    THEN COALESCE(fs.quantity, 0) * p.waga_zeliwa
                WHEN ch.event_id IS NULL THEN p.sztuk * p.waga_zeliwa
                ELSE p.waga_zeliwa END AS weight_kg,
           CASE WHEN ch.event_id IS NULL THEN ch.form_stage ELSE h.production_stage END AS production_stage,
           CASE WHEN ch.event_id IS NOT NULL THEN h.czas
                WHEN ch.form_stage = 'assembled' THEN f.data_zmontowania
                WHEN ch.form_stage = 'casted' THEN f.data_zalania
                WHEN ch.form_stage = 'knockout' THEN f.data_wybicia
                ELSE f.data_ostatniej_modyfikacji END AS czas,
           CASE WHEN ch.event_id IS NULL THEN f.zmodyfikowane_przez ELSE h.operator END AS operator,
           CASE
               WHEN ch.event_id IS NULL THEN ch.form_stage
               WHEN h.production_stage IN ('shipment', 'shimpment') THEN 'shipment'
               WHEN h.production_stage IN ('cooling', 'cooling->knockout') THEN 'cooling'
               WHEN SUBSTR(h.production_stage, 1, 8) = 'naprawa_' THEN 'repair'
               ELSE h.production_stage
           END AS stage_group
    FROM inventory_heads ch
    LEFT JOIN lista_formowania_historia_v2 h ON h.id = ch.event_id
    JOIN lista_formowania_v2 f ON f.id = ch.form_id
    LEFT JOIN form_serials fs ON fs.produkt_id = ch.form_id AND ch.event_id IS NULL
    LEFT JOIN produkty p ON p.produkt_id = f.id_produktu
    WHERE (ch.event_id IS NOT NULL OR ch.form_stage IN ('assembled', 'casted', 'knockout', 'grinding'))
      AND (%s = '' OR LOWER(CONCAT(COALESCE(f.nazwa_produktu, ''), ' ',
              COALESCE(ch.prefix, ''), '-', COALESCE(ch.sn, ''), ' ', COALESCE(f.alias, ''), ' ',
              COALESCE(ch.mes_po_id, ''), ' ', COALESCE(p.customer, ''))) LIKE %s
           OR EXISTS (
               SELECT 1 FROM serials s WHERE s.produkt_id = ch.form_id
                 AND ch.event_id IS NULL
                 AND LOWER(CONCAT(COALESCE(f.nazwa_produktu, ''), ' ', s.prefix, '-', s.sn, ' ',
                     COALESCE(f.alias, ''), ' ', COALESCE(s.mes_po_id, ''), ' ',
                     COALESCE(p.customer, ''))) LIKE %s
           ))
)
"""


WAREHOUSE_FILTER = """
    FROM current_events WHERE stage_group = %s
      AND (stage_group NOT IN ('formed', 'cooling') OR (czas >= '2026-01-01' AND czas < '2027-01-01'))
"""


def warehouse_query_params(status, search):
    search = search.strip().lower()[:100]
    pattern = '%' + search + '%'
    return status, status, status, status, status, status, search, pattern, pattern, status


def load_warehouse_summary(cursor, status, search):
    cursor.execute(WAREHOUSE_CTE + """
        SELECT nazwa_produktu, COUNT(*) AS entry_count,
               CASE WHEN COUNT(casting_quantity) = COUNT(*) THEN SUM(casting_quantity) END AS quantity,
               CASE WHEN COUNT(weight_kg) = COUNT(*) THEN SUM(weight_kg) END AS weight_kg
    """ + WAREHOUSE_FILTER + """
        GROUP BY nazwa_produktu ORDER BY nazwa_produktu
    """, warehouse_query_params(status, search))
    return cursor.fetchall()


def load_form_castings(cursor, forms):
    if not forms:
        return []
    form_ids = tuple(form['form_id'] for form in forms)
    placeholders = ', '.join(['%s'] * len(form_ids))
    status = forms[0]['stage_group']
    grinding = status == 'grinding'
    source = WAREHOUSE_GRINDING_CASTINGS if grinding else WAREHOUSE_SERIALS
    cursor.execute(f"""
        SELECT * FROM ({source}) AS serials
        WHERE produkt_id IN ({placeholders})
        ORDER BY serial_id
    """, (status, *form_ids))
    serials_by_form = {}
    for serial in cursor.fetchall():
        serials_by_form.setdefault(serial['produkt_id'], []).append(serial)

    castings = []
    for form in forms:
        serials = serials_by_form.get(form['form_id'], [])
        for serial in serials:
            casting = dict(form, prefix=serial['prefix'], sn=serial['sn'], mes_po_id=serial['mes_po_id'])
            if grinding:
                weight = serial['casting_weight']
                casting.update(czas=serial['czas'], operator=serial['operator'], casting_quantity=1,
                               weight_kg=weight if weight is not None else form['unit_weight_kg'])
            elif status in ('casted', 'knockout'):
                casting.update(casting_quantity=1, weight_kg=form['unit_weight_kg'])
            castings.append(casting)
    return castings


def load_warehouse(cursor, status='formed', search='', *, page=1):
    """Return a page of 100 entries, or all entries when page is None."""
    if status not in WAREHOUSE_STATUSES:
        raise ValueError('Nieprawidłowy etap magazynu.')
    if page is not None and (not isinstance(page, int) or page < 1):
        raise ValueError('Nieprawidłowy numer strony.')
    stage_column = ''
    if status in ('qa_ok', 'qa_nok'):
        stage_column = """
            CASE WHEN (
                SELECT LOWER(TRIM(d.decyzja)) FROM defects d
                WHERE d.form_id = current_events.form_id AND d.sn = current_events.sn
                ORDER BY d.id DESC LIMIT 1
            ) = 'złomować' THEN 'SCRAP'
            WHEN production_stage = 'qa_ok' THEN 'OK'
            ELSE 'NOK' END AS quality_result,
        """
    elif status == 'repair':
        stage_column = """
            (
                SELECT r.miejsce_naprawy FROM lista_formowania_naprawy r
                WHERE r.form_id = current_events.form_id AND r.sn = current_events.sn
                  AND COALESCE(r.prefix, '') = COALESCE(current_events.prefix, '')
                  AND r.status_naprawy = 'active'
                ORDER BY r.id DESC LIMIT 1
            ) AS miejsce_naprawy,
        """
    sql = WAREHOUSE_CTE + f"""
        SELECT serial_id, form_id, prefix, sn, mes_po_id, nazwa_produktu, alias,
               trail, repeated, customer, stage_group, production_stage, czas, operator,
               casting_quantity, weight_kg, unit_weight_kg,
               {stage_column}
               COUNT(*) OVER () AS total_count
    """ + WAREHOUSE_FILTER + """
        ORDER BY CASE WHEN event_id IS NULL THEN czas END DESC,
                 event_id DESC, serial_id DESC, form_id DESC
    """
    params = warehouse_query_params(status, search)
    if page is not None:
        sql += " LIMIT 100 OFFSET %s"
        params += ((page - 1) * 100,)
    cursor.execute(sql, params)
    items = cursor.fetchall()
    total = int(items[0]['total_count']) if items else 0
    return items, total
