"""Warehouse lifecycle queries run on isolated data, without importing the app."""
from pathlib import Path
import ast
import re
import sqlite3
from types import SimpleNamespace
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
import unittest

from jinja2 import Environment, FileSystemLoader
from flask import Flask, request as flask_request, g as flask_g, render_template, abort, redirect, url_for
from warehouse import (
    WAREHOUSE_STATUSES, format_warehouse_tonnage, load_form_castings,
    load_warehouse, load_warehouse_summary,
)


class Cursor:
    def __init__(self, db):
        self.db = db

    def execute(self, sql, params):
        self.rows = self.db.execute(sql.replace('%s', '?'), params)

    def fetchall(self):
        return [dict(row) for row in self.rows]

    def fetchone(self):
        row = self.rows.fetchone()
        return dict(row) if row else None

    def close(self):
        self.rows.close()


class WarehouseTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.create_function('CONCAT', -1, lambda *args: ''.join(map(str, args)))
        self.db.executescript('''
            CREATE TABLE lista_formowania_historia_v2(
                id INTEGER PRIMARY KEY AUTOINCREMENT, produkt_id INTEGER, prefix TEXT,
                sn INTEGER, production_stage TEXT, czas TEXT, operator TEXT);
            CREATE TABLE lista_formowania_sn(
                id INTEGER PRIMARY KEY, produkt_id INTEGER, prefix TEXT, sn INTEGER,
                mes_po_id TEXT, canceled INTEGER DEFAULT 0, param1 TEXT DEFAULT '0');
            CREATE TABLE lista_formowania_v2(
                id INTEGER PRIMARY KEY, id_produktu INTEGER, nazwa_produktu TEXT,
                alias TEXT, trail TEXT DEFAULT '0', repeated TEXT DEFAULT '0',
                item_status TEXT, data_zmontowania TEXT, data_zalania TEXT, data_wybicia TEXT,
                zmodyfikowane_przez TEXT, data_ostatniej_modyfikacji TEXT);
            CREATE TABLE produkty(produkt_id INTEGER, customer TEXT, sztuk INTEGER, waga_zeliwa NUMERIC);
            CREATE TABLE defects(id INTEGER PRIMARY KEY, form_id INTEGER, sn INTEGER, decyzja TEXT);
            CREATE TABLE lista_formowania_naprawy(
                id INTEGER PRIMARY KEY, form_id INTEGER, prefix TEXT, sn INTEGER,
                status_naprawy TEXT, miejsce_naprawy TEXT);
            CREATE TABLE grinding(id INTEGER PRIMARY KEY, item_id INTEGER, prefix TEXT,
                sn INTEGER, waga_zeliwa NUMERIC, czas TEXT, operator TEXT, mode TEXT);
            INSERT INTO produkty VALUES (123,'Liebherr',2,125.5);
        ''')
        self.cursor = Cursor(self.db)

    def casting(self, form_id, sn=123, alias=None):
        self.db.execute('INSERT INTO lista_formowania_v2(id,id_produktu,nazwa_produktu,alias) '
                        'VALUES (?,123,?,?)', (form_id,'LIEBHERR 14447790',alias))
        self.db.execute('INSERT INTO lista_formowania_sn(id,produkt_id,prefix,sn,mes_po_id) '
                        "VALUES (?,?,'LT',?,'ORDER-1')", (form_id,form_id,sn))

    def event(self, form_id, stage, sn=None, prefix=None):
        self.db.execute('UPDATE lista_formowania_v2 SET item_status = ? WHERE id = ?', (stage, form_id))
        self.db.execute('INSERT INTO lista_formowania_historia_v2 '
                        '(produkt_id,production_stage,sn,prefix,czas,operator) VALUES (?,?,?,?,?,?)',
                        (form_id,stage,sn,prefix,'2026-10-30 10:00:00','operator'))

    def rows(self, status, **options):
        return load_warehouse(self.cursor,status=status,**options)[0]

    def test_all_requested_status_spellings_map_to_their_stage(self):
        groups = {
            'formed':['formed'], 'assembled':['assembled'], 'casted':['casted'],
            'cooling':['cooling','cooling->knockout'], 'knockout':['knockout'],
            'grinding':['grinding'],
            'qa_ok':['qa_ok'], 'qa_nok':['qa_nok'], 'shipment':['shimpment','shipment'],
        }
        form_id = 0
        for stages in groups.values():
            for stage in stages:
                form_id += 1
                self.casting(form_id)
                self.event(form_id,stage)
        for group, stages in groups.items():
            with self.subTest(group=group):
                rows = self.rows(group)
                self.assertEqual({r['production_stage'] for r in rows},set(stages))
                self.assertEqual(len(rows),len(stages))

    def test_form_tonnage_counts_each_form_once_and_casting_weight_is_per_serial(self):
        self.casting(1)
        self.db.execute("INSERT INTO lista_formowania_sn VALUES (2,1,'LT',124,'ORDER-1',0,'0')")
        self.db.execute("INSERT INTO lista_formowania_v2(id,id_produktu,nazwa_produktu) VALUES (3,123,'STILL')")
        self.event(1,'assembled')
        self.db.execute("UPDATE lista_formowania_v2 SET item_status='assembled', data_zmontowania='2025-12-31', zmodyfikowane_przez='montaz' WHERE id=3")
        self.assertEqual(self.rows('assembled')[0]['czas'], '2025-12-31')
        self.assertEqual(self.rows('assembled')[0]['operator'], 'montaz')
        self.assertEqual({r['form_id']: r['weight_kg'] for r in self.rows('assembled')}, {1:251, 3:251})
        self.assertEqual([r['form_id'] for r in self.rows('assembled', search='LT-124')], [1])
        self.db.execute("UPDATE lista_formowania_v2 SET item_status='casted' WHERE id=1")
        self.assertEqual([r['form_id'] for r in self.rows('assembled')], [3])
        self.event(1,'casted')
        self.assertEqual([r['weight_kg'] for r in self.rows('casted')], [251])
        self.assertEqual(load_warehouse_summary(self.cursor, 'casted', '')[0]['quantity'], 2)
        self.event(1,'knockout')
        self.assertEqual(self.rows('casted'), [])
        knockout = self.rows('knockout')
        self.assertEqual([(r['casting_quantity'], r['weight_kg']) for r in knockout], [(2, 251)])
        self.assertEqual([r['sn'] for r in load_form_castings(self.cursor, knockout)], [123, 124])

    def test_only_current_stage_and_matching_physical_casting_are_shown(self):
        self.casting(1)
        self.casting(2,alias='LT-123')
        self.event(1,'formed')
        self.event(1,'assembled')
        self.event(1,'shimpment',sn=123,prefix='LT')
        self.event(2,'formed')
        self.event(2,'grinding',sn=123,prefix='OTHER')
        self.event(2,'qa_ok',sn=999,prefix='LT')
        self.assertEqual([r['form_id'] for r in self.rows('shipment')],[1])
        self.assertEqual([r['form_id'] for r in self.rows('formed')],[2])
        self.assertEqual(self.rows('assembled'),[])
        self.assertEqual(self.rows('qa_ok'),[])

    def test_qa_change_from_ok_to_nok_moves_only_the_matching_casting_once(self):
        self.casting(1)
        self.casting(2,alias='LT-123')
        self.event(1,'qa_ok',123,'LT')
        self.event(1,'qa_ok',123,'LT')
        self.event(2,'qa_ok',123,'LT')
        self.assertEqual({r['form_id'] for r in self.rows('qa_ok')},{1,2})
        self.assertEqual(self.rows('qa_nok'),[])
        original_history = list(self.db.execute(
            'SELECT * FROM lista_formowania_historia_v2 WHERE produkt_id=2'))
        self.event(1,'qa_nok',123,'LT')
        self.event(1,'qa_nok',123,'LT')
        ok,total_ok = load_warehouse(self.cursor,status='qa_ok')
        nok,total_nok = load_warehouse(self.cursor,status='qa_nok')
        self.assertEqual([r['form_id'] for r in ok],[2])
        self.assertEqual([r['form_id'] for r in nok],[1])
        self.assertEqual((total_ok,total_nok),(1,1))
        self.assertEqual(nok[0]['production_stage'],'qa_nok')
        all_rows = [r for status in WAREHOUSE_STATUSES for r in self.rows(status)]
        self.assertEqual(len(all_rows),2)
        self.assertEqual(len({r['serial_id'] for r in all_rows}),2)
        self.assertEqual(list(self.db.execute(
            'SELECT * FROM lista_formowania_historia_v2 WHERE produkt_id=2')),original_history)
        self.assertEqual(self.rows('qa_nok'),nok)

    def test_form_events_expand_to_castings_and_specific_events_override_individually(self):
        self.casting(1)
        self.db.execute("INSERT INTO lista_formowania_sn(id,produkt_id,prefix,sn) VALUES (2,1,'LT',124)")
        self.event(1,'formed')
        self.event(1,'knockout',sn=123,prefix='LT')
        self.assertEqual([r['sn'] for r in self.rows('formed')],[124])
        self.assertEqual([r['sn'] for r in self.rows('knockout')],[123])

    def test_removal_events_do_not_restore_an_older_stage(self):
        self.casting(1)
        self.event(1,'grinding')
        self.event(1,'qa_ok',123,'LT')
        self.event(1,'shimpment',123,'LT')
        self.event(1,'shimpment-removed',123,'LT')
        self.assertEqual(self.rows('shipment'),[])
        self.assertEqual(self.rows('qa_ok'),[])
        self.event(1,'qa_canceled',123,'LT')
        self.assertEqual(self.rows('qa_ok'),[])
        self.assertEqual(self.rows('grinding'),[])
        self.event(1,'qa_ok',123,'LT')
        self.event(1,'shimpment',123,'LT')
        self.assertEqual(len(self.rows('shipment')),1)

    def test_real_shipment_removal_does_not_expose_older_qa_or_duplicate_entries(self):
        self.casting(1)
        self.casting(2,alias='LT-123')  # Same serial, separate physical casting.
        self.db.execute("INSERT INTO lista_formowania_sn(id,produkt_id,prefix,sn) VALUES (3,1,'LT',124)")
        self.event(1,'grinding')
        self.event(1,'qa_ok',123,'LT')
        self.event(1,'qa_ok',123,'LT')  # Repeated decisions must not duplicate inventory rows.
        self.event(1,'qa_ok',124,'LT')
        self.event(2,'qa_ok',123,'LT')
        self.event(1,'shimpment',123,'LT')
        self.event(1,'shimpment',123,'LT')
        self.event(1,'shimpment',124,'LT')
        self.event(2,'shimpment',123,'LT')
        self.db.executescript('''
            CREATE TABLE shipments_items(id INTEGER,ship_id INTEGER,form_id INTEGER,sn TEXT,status TEXT);
            INSERT INTO shipments_items VALUES (10,7,1,'LT-123','active'),
                (11,7,1,'LT-124','active'),(12,7,2,'LT-123','active');
        ''')
        other_history = list(self.db.execute('SELECT * FROM lista_formowania_historia_v2 WHERE produkt_id=2'))
        self.assertEqual(len(self.rows('shipment')),3)
        self.assertEqual(self.rows('qa_ok'),[])

        def history_qa(form_id,sn,prefix,stage,operator):
            self.db.execute('INSERT INTO lista_formowania_historia_v2 '
                            '(produkt_id,sn,prefix,production_stage,operator) VALUES (?,?,?,?,?)',
                            (form_id,sn,prefix,stage,operator))

        scope = dict(g=SimpleNamespace(user=True),session={'user_id':18,'user':'packer'},
            request=SimpleNamespace(referrer='/edit_shipment/7'),
            query_db=lambda sql: [dict(r) for r in self.db.execute(sql)],
            query_update=self.db.execute,history_qa=history_qa,
            history_shipment=lambda *args: None,
            redirect_to_previous=lambda fallback: '/edit_shipment/7')
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse(root.joinpath('main.py').read_text(encoding='utf-8'))
        route = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='del_item_shipment')
        route.decorator_list = []
        exec(compile(ast.Module(body=[route],type_ignores=[]),'main.py','exec'),scope)
        scope['del_item_shipment']('10')
        shipped = self.rows('shipment')
        received = self.rows('qa_ok')
        self.assertEqual({(r['form_id'],r['sn']) for r in shipped},{(1,124),(2,123)})
        self.assertEqual(received,[])
        all_rows = [r for status in WAREHOUSE_STATUSES for r in self.rows(status)]
        self.assertEqual(len(all_rows),2)
        self.assertEqual(len({r['serial_id'] for r in all_rows}),2)
        self.assertEqual(list(self.db.execute('SELECT * FROM lista_formowania_historia_v2 WHERE produkt_id=2')),other_history)
        self.assertEqual(self.db.execute('SELECT status FROM shipments_items WHERE id=10').fetchone()[0],'inactive')
        self.assertEqual(self.rows('qa_ok'),received)  # Refreshing does not duplicate entries.

    def test_latest_record_wins_even_when_its_status_is_not_in_dropdown(self):
        self.casting(1)
        self.event(1,'formed')
        self.event(1,'qa_ok',123,'LT')
        self.event(1,'comment-edited',123,'LT')
        self.assertEqual(self.rows('formed'),[])
        self.assertEqual(self.rows('qa_ok'),[])
        self.event(1,'assembled')  # A later form-wide event supersedes older per-casting entries.
        self.assertEqual([r['production_stage'] for r in self.rows('assembled')],['assembled'])

    def test_repair_uses_latest_history_status_per_casting(self):
        self.casting(1)
        self.db.execute("UPDATE lista_formowania_sn SET canceled = NULL WHERE id = 1")
        self.db.execute("INSERT INTO lista_formowania_sn VALUES (2,1,'LT',124,'ORDER-1',0,'0')")
        self.db.execute("INSERT INTO lista_formowania_sn VALUES (3,1,'LT',125,'ORDER-1',0,'0')")
        self.event(1, 'naprawa_szlif', 123, 'LT')
        self.event(1, 'naprawa_mech', 124, 'LT')
        self.event(1, 'koniec_naprawy', 124, 'LT')
        self.event(1, 'naprawaXmal', 125, 'LT')
        self.db.executescript("""
            INSERT INTO lista_formowania_naprawy VALUES
                (1,1,'LT',123,'active','odlewnia'),
                (2,1,'LT',123,'active','szlifiernia'),
                (3,1,'LT',123,'incative','malarnia'),
                (4,1,'OTHER',123,'active','spawalnia'),
                (5,2,'LT',123,'active','obróbka CNC');
        """)

        self.assertEqual([(row['sn'], row['production_stage'], row['miejsce_naprawy'])
                          for row in self.rows('repair')], [(123, 'naprawa_szlif', 'szlifiernia')])
        self.assertEqual(load_warehouse_summary(self.cursor, 'repair', '')[0]['quantity'], 1)
        self.db.execute("UPDATE lista_formowania_naprawy SET status_naprawy = 'incative' WHERE id < 3")
        self.assertIsNone(self.rows('repair')[0]['miejsce_naprawy'])

    def test_canceled_removed_and_duplicate_serial_records_do_not_inflate_inventory(self):
        for form_id in (1,2,3):
            self.casting(form_id)
            self.event(form_id,'formed')
        self.db.execute('UPDATE lista_formowania_sn SET canceled=1 WHERE id=1')
        self.db.execute("UPDATE lista_formowania_sn SET param1='1' WHERE id=2")
        self.db.execute("INSERT INTO lista_formowania_sn(id,produkt_id,prefix,sn) VALUES (4,3,'LT',123)")
        self.assertEqual([r['form_id'] for r in self.rows('formed')],[3])
        self.event(3,'canceled by office')
        self.assertEqual(self.rows('formed'),[])

    def test_latest_100_search_and_validation(self):
        for form_id in range(1,106):
            self.casting(form_id,sn=form_id)
            self.event(form_id,'formed')
        items,total = load_warehouse(self.cursor)
        self.assertEqual(total,105)
        self.assertEqual([r['sn'] for r in items],list(range(105,5,-1)))
        second_items,second_total = load_warehouse(self.cursor,page=2)
        self.assertEqual([r['sn'] for r in second_items],[5,4,3,2,1])
        self.assertEqual(second_total,total)
        all_items, all_total = load_warehouse(self.cursor, page=None)
        self.assertEqual(all_total, total)
        self.assertEqual(all_items, items + second_items)
        self.assertFalse({r['serial_id'] for r in items} & {r['serial_id'] for r in second_items})
        with self.assertRaises(ValueError): load_warehouse(self.cursor,page=0)
        self.assertEqual([r['sn'] for r in self.rows('formed',search='LT-104')],[104])
        self.assertEqual(len(self.rows('formed',search='liebherr')),100)
        self.assertEqual(self.rows('formed',search="' OR 1=1 --"),[])
        with self.assertRaises(ValueError): load_warehouse(self.cursor,status='invalid')

    def test_only_formed_and_cooling_are_limited_to_2026(self):
        for form_id, stage, timestamp in [
            (1,'formed','2025-12-31 23:59:59'),
            (2,'formed','2026-01-01 00:00:00'),
            (3,'formed','2026-12-31 23:59:59'),
            (4,'formed','2027-01-01 00:00:00'),
            (5,'assembled','2025-12-31 23:59:59'),
            (6,'casted','2025-12-31 23:59:59'),
            (7,'casted','2026-01-01 00:00:00'),
            (8,'casted','2026-12-31 23:59:59'),
            (9,'casted','2027-01-01 00:00:00'),
            (10,'cooling','2025-12-31 23:59:59'),
            (11,'cooling','2026-01-01 00:00:00'),
            (12,'cooling->knockout','2026-12-31 23:59:59'),
            (13,'cooling->knockout','2027-01-01 00:00:00'),
        ]:
            self.casting(form_id)
            self.event(form_id,stage)
            self.db.execute('UPDATE lista_formowania_historia_v2 SET czas=? WHERE produkt_id=?',
                            (timestamp,form_id))
            if stage == 'casted':
                self.db.execute('UPDATE lista_formowania_v2 SET data_zalania=? WHERE id=?',
                                (timestamp,form_id))
        self.assertEqual({r['form_id'] for r in self.rows('formed')},{2,3})
        self.assertEqual({r['form_id'] for r in self.rows('casted')},{6,7,8,9})
        self.assertEqual({r['form_id'] for r in self.rows('cooling')},{11,12})
        self.assertEqual([r['form_id'] for r in self.rows('assembled')],[5])

    def test_template_renders_status_filter_and_empty_state(self):
        env = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1]/'templates'),
                          autoescape=True)
        template = env.get_template('warehouse.html')
        html = template.render(items=[],total=0,page=1,pages=1,status='formed',search='',
                               statuses=WAREHOUSE_STATUSES,first=1,last=0,session={'user':'tester'},
                               url_for=lambda endpoint,**params: '/'+endpoint)
        self.assertIn('Brak odlewów',html)
        self.assertEqual(html.count('<option '),10)
        self.assertIn('<option value="repair">W naprawie</option>', html)
        self.assertIn('Magazyn',html)
        self.assertIn('paging: false',html)
        self.assertIn('aria-label="Strony magazynu"',html)
        self.assertNotIn('colspan=',html)

    def test_all_visible_stages_group_castings_and_total_forms_castings_and_tonnage(self):
        env = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1]/'templates'),
                          autoescape=True)
        template = env.get_template('warehouse.html')
        for form_id in (1, 2, 3):
            self.casting(form_id, sn=100 + form_id)
        self.db.executescript("""
            UPDATE lista_formowania_v2 SET nazwa_produktu='STILL' WHERE id=3;
            INSERT INTO lista_formowania_sn(id,produkt_id,prefix,sn,canceled) VALUES
                (4,1,'LT',104,0), (5,1,'LT',105,1);
            INSERT INTO grinding(id,item_id,prefix,sn,waga_zeliwa,mode) VALUES
                (1,1,'LT',101,200,'1'), (2,2,'LT',102,NULL,'1'),
                (3,3,'LT',103,NULL,'1'), (4,1,'LT',104,NULL,'1'),
                (5,1,'LT',105,900,'1');
        """)
        for status in ('assembled', 'casted', 'knockout', 'grinding', 'qa_ok', 'qa_nok', 'shipment'):
            with self.subTest(status=status):
                for form_id in (1, 2, 3):
                    stage = 'shimpment' if status == 'shipment' and form_id == 2 else status
                    self.event(form_id, stage)
                items = self.rows(status)
                html = template.render(
                    items=items, total=len(items), page=1, pages=1, status='qa_received' if status in ('qa_ok', 'qa_nok') else status, search='',
                    format_tonnage=format_warehouse_tonnage,
                    details=load_form_castings(self.cursor, items)
                    if status in ('assembled', 'casted', 'knockout', 'grinding') else items,
                    statuses=WAREHOUSE_STATUSES, first=1, last=len(items), session={'user':'tester'},
                    url_for=lambda endpoint, **params: '/quality?sn=' + params['sn']
                    if 'sn' in params else '/' + endpoint)
                self.assertEqual(html.count('<table '), 1)
                self.assertNotIn('id="warehouse-tabs"', html)
                self.assertIn('pageLength: 50', html)
                body = html.split('<tbody>', 1)[1].split('</tbody>', 1)[0]
                rows = re.findall(r'<tr>(.*?)</tr>', body, re.S)
                self.assertEqual(len(rows), 2)
                totals = {
                    'assembled': ('0,502', '0,251', '0,753'),
                    'grinding': ('0,451', '0,126', '0,577'),
                }
                first_weight, second_weight, total_weight = totals.get(status, ('0,377', '0,126', '0,502'))
                for row, name, expected_lines, expected_counts in (
                    (rows[0], 'LIEBHERR 14447790', {1: ['101', '104'], 2: ['102']}, ['2', '3', first_weight]),
                    (rows[1], 'STILL', {3: ['103']}, ['1', '1', second_weight]),
                ):
                    self.assertIn(f'<td>{name}</td>', row)
                    mes_cell, serial_cell = row.split('</td>', 2)[:2]
                    form_ids = re.findall(r'<div>(\d+)</div>', mes_cell)
                    lines = re.findall(r'<div class="text-nowrap">(.*?)</div>', serial_cell, re.S)
                    self.assertEqual(len(form_ids), len(lines))
                    self.assertEqual(len(form_ids), len(expected_lines))
                    actual_lines = {
                        int(form_id): sorted(re.findall(r'href="/quality\?sn=LT-(\d+)"', line))
                        for form_id, line in zip(form_ids, lines)
                    }
                    self.assertEqual(actual_lines, expected_lines)
                    self.assertEqual(re.findall(r'<td class="text-center"[^>]*>([^<]+)</td>', row), expected_counts)
                footer = html.split('<tfoot', 1)[1].split('</tfoot>', 1)[0]
                self.assertIn('>Razem</th>', footer)
                self.assertEqual(re.findall(r'<td class="text-center">([^<]+)</td>', footer),
                                 ['3', '4', total_weight])

    def test_repeat_badge_uses_legacy_alias_without_marking_original(self):
        self.casting(1, sn=1040)
        self.casting(2, sn=1040)
        self.db.execute("UPDATE lista_formowania_v2 SET repeated=1 WHERE id=1")
        self.db.execute("UPDATE lista_formowania_v2 SET alias='AE-1040' WHERE id=2")
        for form in (1, 2):
            self.event(form, 'qa_ok', 1040, 'LT')
        self.db.execute("INSERT INTO lista_formowania_sn(id,produkt_id,prefix,sn) VALUES (3,1,'LT',1041)")
        self.event(1, 'qa_ok', 1041, 'LT')
        items = self.rows('qa_ok')
        env = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1]/'templates'),
                          autoescape=True)
        html = env.get_template('warehouse.html').render(
            items=items, total=2, page=1, pages=1, status='qa_received', search='',
            format_tonnage=format_warehouse_tonnage,
            statuses=WAREHOUSE_STATUSES, first=1, last=2, session={'user':'tester'},
            url_for=lambda endpoint, **params: '/'+endpoint)
        self.assertEqual(html.count('<span class="badge badge-primary">Tak</span>'), 1)
        self.assertIn('<th scope="col">Powtórka</th>', html)
        self.assertIn('<td><div>Nie</div><div><span class="badge badge-primary">Tak</span></div></td>', html)
        self.assertNotIn('AE-1040', html)
        self.assertIn('Podsumowanie odlewów odebranych jakościowo', html)
        rows = html.split('<tbody>', 1)[1].split('</tbody>', 1)[0]
        self.assertEqual(rows.count('<tr>'), 1)
        serial_lines = rows.split('<div class="text-nowrap">')[1:]
        self.assertEqual(len(serial_lines), 2)
        self.assertTrue(any('LT-1040' in line and 'LT-1041' in line for line in serial_lines))
        self.assertIn('<td class="text-center">2</td><td class="text-center">3</td><td class="text-center">0,377</td>', html)

    def test_standard_quality_links_and_database_pagination_after_alias_rollback(self):
        for form_id in range(1,106):
            self.casting(form_id,sn=form_id)
            self.event(form_id,'qa_ok',form_id,'LT')
        self.casting(106,sn=106)
        self.event(106,'qa_nok',106,'LT')
        self.db.execute("UPDATE lista_formowania_v2 SET nazwa_produktu='LIEBHERR B' WHERE id > 5")
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse(root.joinpath('main.py').read_text(encoding='utf-8'))
        functions = [n for n in tree.body if isinstance(n,ast.FunctionDef)
                     and n.name in ('warehouse','quality')]
        for node in functions:
            node.decorator_list = []
        scope = dict(request=flask_request,g=flask_g,mysql=SimpleNamespace(
            new_cursor=lambda **kw: Cursor(self.db)),load_warehouse=load_warehouse,
            load_form_castings=load_form_castings,
            load_warehouse_summary=load_warehouse_summary,
            format_warehouse_tonnage=format_warehouse_tonnage,
            WAREHOUSE_STATUSES=WAREHOUSE_STATUSES,render_template=render_template,
            abort=abort,redirect=redirect,url_for=url_for,
            qa_sn_search=lambda: {'standard_quality_search':flask_request.args.get('sn')})
        exec(compile(ast.Module(body=functions,type_ignores=[]),'main.py','exec'),scope)
        app = Flask(__name__,template_folder=str(root/'templates'))
        app.secret_key = 'warehouse-test'
        app.before_request(lambda: setattr(flask_g,'user',SimpleNamespace(username='tester')))
        app.add_url_rule('/warehouse',view_func=scope['warehouse'])
        app.add_url_rule('/quality',view_func=scope['quality'])
        app.add_url_rule('/production_orders',endpoint='production_orders',view_func=lambda: '')
        app.add_url_rule('/logout',endpoint='logout',view_func=lambda: '')
        app.add_url_rule('/foundry_office',endpoint='forming',view_func=lambda: '')
        client=app.test_client()
        class Links(HTMLParser):
            def __init__(self): super().__init__(); self.serials=[]; self.pages=[]
            def handle_starttag(self,tag,attrs):
                attrs=dict(attrs)
                if tag=='a' and attrs.get('title')=='Otwórz historię odlewu w Quality':
                    self.serials.append(attrs['href'])
                if tag=='a' and attrs.get('class')=='page-link': self.pages.append(attrs['href'])
        self.db.execute("UPDATE lista_formowania_sn SET canceled=1 WHERE id=105")
        self.db.execute("UPDATE lista_formowania_sn SET canceled=NULL WHERE id=104")
        self.event(103, 'qa_canceled', 103, 'LT')
        response=client.get('/warehouse?status=qa_received&q=liebherr')
        self.assertEqual(response.status_code,200)
        html=response.get_data(as_text=True)
        parser=Links(); parser.feed(html)
        self.assertEqual(len(parser.serials),103)
        self.assertIn('/quality?sn=LT-106', parser.serials)
        for excluded_sn in (103, 104, 105):
            self.assertNotIn(f'/quality?sn=LT-{excluded_sn}', parser.serials)
        self.assertIn('<td class="text-center">103</td><td class="text-center">12,927</td>', html)
        self.assertEqual(html.count('<table '), 1)
        self.assertNotIn('id="warehouse-all-totals"', html)
        self.assertFalse(parser.pages)
        self.assertNotIn('form_id=',html)
        self.assertNotIn('original_for=',html)
        self.assertEqual(parse_qs(urlsplit(parser.serials[0]).query),{'sn':['LT-5']})
        self.assertEqual(client.get(parser.serials[0]).get_json(),{'standard_quality_search':'LT-5'})
        for form_id in (103, 104, 105):
            self.event(form_id, 'qa_nok', form_id, 'LT')
        self.event(103, 'qa_canceled', 103, 'LT')
        self.db.execute("INSERT INTO lista_formowania_sn(id,produkt_id,prefix,sn) VALUES (116,106,'LT',116)")
        self.event(106, 'qa_nok', 116, 'LT')
        self.db.execute("INSERT INTO defects VALUES (1,106,106,'złomować'), (2,106,116,'złomować'), (3,106,116,'spawanie')")
        received_html = client.get('/warehouse?status=qa_received').get_data(as_text=True)
        received = Links(); received.feed(received_html)
        self.assertCountEqual(received.serials, [
            f'/quality?sn=LT-{sn}' for sn in (*range(1, 103), 104, 106, 116)
        ])
        self.assertIn('Podsumowanie odlewów odebranych jakościowo', received_html)
        self.assertIn('<th scope="col">Wynik</th>', received_html)
        self.assertIn('title="LT-1">OK</span>', received_html)
        self.assertIn('title="LT-106">SCRAP</span>', received_html)
        self.assertIn('class="badge badge-danger" title="LT-116">NOK</span>', received_html)
        self.assertIn('<td class="text-center">104</td><td class="text-center">105</td><td class="text-center">13,178</td>', received_html)
        for legacy_status in ('qa_ok', 'qa_nok'):
            self.assertEqual(client.get('/warehouse', query_string={'status': legacy_status}).get_data(as_text=True),
                             received_html)
        self.assertEqual(client.get('/warehouse?status=invalid').status_code,400)
        for removed_status in ('formed', 'cooling'):
            self.assertEqual(client.get('/warehouse', query_string={'status': removed_status}).status_code,400)
        for form_id in (107, 108, 109):
            self.casting(form_id, sn=form_id)
        self.db.executemany(
            "INSERT INTO lista_formowania_sn VALUES (?,?,'LT',?,'ORDER-1',0,'0')",
            [(110, 107, 110), (111, 107, 111), (112, 108, 112)])
        self.db.execute("UPDATE lista_formowania_v2 SET item_status='assembled' WHERE id >= 107")
        default_response = client.get('/warehouse')
        self.assertEqual(default_response.status_code,200)
        default_html = default_response.get_data(as_text=True)
        self.assertIn('value="assembled" selected>Formy zmontowane', default_html)
        self.assertIn('3 form</span>', default_html)
        self.assertIn('<td class="text-center">3</td><td class="text-center">6</td>', default_html)
        self.assertIn('<th scope="row">Razem</th><td></td><td></td><td class="text-center">3</td><td class="text-center">6</td>', default_html)
        summary_rows = default_html.split('<tbody>', 1)[1].split('</tbody>', 1)[0]
        self.assertNotIn('id="warehouse-tabs"', default_html)
        self.assertNotIn('id="warehouse-table"', default_html)
        self.assertEqual(default_html.count('<table '), 1)
        self.assertIn('<th scope="col">MES</th><th scope="col">Numery seryjne odlewów</th><th scope="col">Nazwa odlewu</th>', default_html)
        self.assertIn('.warehouse-row-hover > tbody > tr:not(:first-child):hover', default_html)
        self.assertNotIn('table-hover', default_html)
        self.assertIn('<td><div>109</div><div>108</div><div>107</div></td>', summary_rows)
        self.assertIn("$('.warehouse-summary-table').DataTable(", default_html)
        self.assertIn('paging: true', default_html)
        self.assertIn('pageLength: 50', default_html)
        self.assertIn("lengthMenu: [[50, 100, -1], [50, 100, 'Wszystkie']]", default_html)
        self.assertNotIn('<nav aria-label="Strony magazynu"', default_html)
        self.assertIn('searching: false', default_html)
        self.assertIn('autoWidth: true', default_html)
        self.assertIn('targets: [-3, -2, -1]', default_html)
        self.assertEqual(summary_rows.count('<tr>'), 1)
        self.assertNotIn('Forma ', summary_rows)
        serial_cell = summary_rows.split('<td>', 2)[2].split('</td>', 1)[0]
        form_serials = []
        for form in serial_cell.split('<div class="text-nowrap">')[1:]:
            parser = Links(); parser.feed(form.split('</div>', 1)[0])
            form_serials.append(parser.serials)
        self.assertCountEqual(form_serials, [
            ['/quality?sn=LT-107', '/quality?sn=LT-110', '/quality?sn=LT-111'],
            ['/quality?sn=LT-108', '/quality?sn=LT-112'],
            ['/quality?sn=LT-109'],
        ])
        assembled_links = Links(); assembled_links.feed(default_html)
        self.assertEqual(len(assembled_links.serials), 6)
        self.db.execute("UPDATE lista_formowania_sn SET canceled=1 WHERE id=112")
        self.db.execute("UPDATE lista_formowania_sn SET param1='1' WHERE id=111")
        self.db.execute("UPDATE lista_formowania_sn SET canceled=NULL WHERE id=110")
        filtered_html = client.get('/warehouse', query_string={'q': 'LT-111'}).get_data(as_text=True)
        filtered_links = Links(); filtered_links.feed(filtered_html)
        self.assertEqual(filtered_links.serials, ['/quality?sn=LT-107', '/quality?sn=LT-111'])
        self.assertNotIn('LT-112', client.get('/warehouse').get_data(as_text=True))
        self.db.execute("UPDATE lista_formowania_sn SET canceled=0, param1='0' WHERE id IN (110,111)")
        self.db.execute('DELETE FROM lista_formowania_sn WHERE id = 112')
        refreshed_html = client.get('/warehouse').get_data(as_text=True)
        self.assertIn('<th scope="row">Razem</th><td></td><td></td><td class="text-center">3</td><td class="text-center">5</td>', refreshed_html)
        refreshed_links = Links(); refreshed_links.feed(refreshed_html)
        self.assertEqual(len(refreshed_links.serials), 5)
        self.db.execute("UPDATE lista_formowania_v2 SET item_status='casted', data_zalania='2025-12-31' WHERE id >= 107")
        casted_html = client.get('/warehouse?status=casted').get_data(as_text=True)
        casted_links = Links(); casted_links.feed(casted_html)
        self.assertCountEqual(casted_links.serials, refreshed_links.serials)
        self.assertEqual(casted_html.count('<table '), 1)
        casted_rows = casted_html.split('<tbody>', 1)[1].split('</tbody>', 1)[0]
        self.assertEqual(casted_rows.count('<tr>'), 1)
        self.assertIn('<td class="text-center">3</td><td class="text-center">5</td><td class="text-center" data-order="627.5">0,628</td>', casted_rows)
        self.assertIn('<th scope="row">Razem</th><td></td><td></td><td></td><td></td><td class="text-center">3</td><td class="text-center">5</td><td class="text-center">0,628</td>', casted_html)
        self.db.execute("UPDATE lista_formowania_sn SET canceled=NULL WHERE id=110")
        self.db.execute("UPDATE lista_formowania_sn SET canceled=1 WHERE id=111")
        filtered_casted = Links()
        filtered_casted.feed(client.get('/warehouse?status=casted').get_data(as_text=True))
        self.assertCountEqual(filtered_casted.serials, ['/quality?sn=LT-107', '/quality?sn=LT-108', '/quality?sn=LT-109'])
        self.db.execute("UPDATE lista_formowania_sn SET canceled=0 WHERE id IN (110, 111)")
        for form_id in (107, 108, 109):
            self.event(form_id, 'knockout')
        self.db.execute("UPDATE lista_formowania_v2 SET item_status='knockout' WHERE id=106")
        knockout_html = client.get('/warehouse?status=knockout').get_data(as_text=True)
        knockout_links = Links(); knockout_links.feed(knockout_html)
        self.assertEqual(knockout_links.serials, casted_links.serials)
        self.assertIn('Podsumowanie form wybitych', knockout_html)
        self.assertEqual(knockout_html.count('<table '), 1)
        knockout_rows = knockout_html.split('<tbody>', 1)[1].split('</tbody>', 1)[0]
        self.assertEqual(knockout_rows.count('<tr>'), 1)
        self.assertEqual(knockout_rows.count('<div class="text-nowrap">'), 3)
        self.assertIn('<td class="text-center">3</td><td class="text-center">5</td><td class="text-center" data-order="627.5">0,628</td>', knockout_rows)
        self.assertIn('<th scope="row">Razem</th><td></td><td></td><td></td><td></td><td class="text-center">3</td><td class="text-center">5</td><td class="text-center">0,628</td>', knockout_html)
        self.db.execute("UPDATE lista_formowania_sn SET canceled=NULL WHERE id=110")
        self.db.execute("UPDATE lista_formowania_sn SET canceled=1 WHERE id=111")
        filtered_knockout = Links()
        filtered_knockout.feed(client.get('/warehouse?status=knockout').get_data(as_text=True))
        self.assertCountEqual(filtered_knockout.serials, filtered_casted.serials)
        self.event(109, 'qa_ok', sn=109, prefix='LT')
        latest_knockout = Links()
        latest_knockout.feed(client.get('/warehouse?status=knockout').get_data(as_text=True))
        self.assertCountEqual(latest_knockout.serials, ['/quality?sn=LT-107', '/quality?sn=LT-108'])
        self.db.execute("UPDATE lista_formowania_sn SET canceled=0 WHERE id IN (110, 111)")
        self.event(107, 'grinding')
        self.event(108, 'grinding')
        self.event(109, 'grinding')
        self.event(109, 'grinding-repaired')
        self.db.execute("UPDATE lista_formowania_v2 SET item_status='grinding' WHERE id=109")
        self.db.executescript("""
            INSERT INTO lista_formowania_sn VALUES (113,108,'LT',900,'ORDER-1',0,'0'),
                (114,108,'LT',902,'ORDER-1',1,'0'),
                (115,108,'LT',903,'ORDER-1',NULL,'0');
            INSERT INTO grinding VALUES (1,107,'LT',107,100,'2026-11-23','starszy wpis','1'),
                (2,107,'LT',107,150,'2026-11-24','szlifierz','2'),
                (3,108,'LT',900,NULL,'2026-11-24','szlifierz','3'),
                (4,109,'LT',109,200,'2026-11-24','szlifierz','1'),
                (5,107,'LT',107,999,'2026-11-25','pomijany wpis','4'),
                (6,108,'LT',901,999,'2026-11-25','pomijany wpis','0'),
                (7,108,'LT',902,999,'2026-11-25','szlifierz','1'),
                (8,108,'LT',903,999,'2026-11-25','szlifierz','1'),
                (9,108,'LT',904,999,'2026-11-25','szlifierz','1');
        """)
        grinding_html = client.get('/warehouse?status=grinding').get_data(as_text=True)
        grinding_links = Links(); grinding_links.feed(grinding_html)
        self.assertEqual(grinding_links.serials, ['/quality?sn=LT-900', '/quality?sn=LT-107'])
        self.assertIn('Podsumowanie form oczyszczonych', grinding_html)
        self.assertEqual(grinding_html.count('<table '), 1)
        grinding_rows = grinding_html.split('<tbody>', 1)[1].split('</tbody>', 1)[0]
        self.assertEqual(grinding_rows.count('<tr>'), 1)
        self.assertEqual(grinding_rows.count('<div class="text-nowrap">'), 2)
        self.assertIn('<td class="text-center">2</td><td class="text-center">2</td><td class="text-center" data-order="275.5">0,276</td>', grinding_rows)
        self.assertIn('<th scope="row">Razem</th><td></td><td></td><td></td><td></td><td class="text-center">2</td><td class="text-center">2</td><td class="text-center">0,276</td>', grinding_html)
        self.assertNotIn('starszy wpis', grinding_html)
        self.assertNotIn('pomijany wpis', grinding_html)
        self.assertIn('LT-900', client.get('/warehouse?status=grinding&q=LT-900').get_data(as_text=True))
        for visible_status in ('assembled', 'casted', 'knockout', 'grinding', 'qa_received', 'repair', 'shipment'):
            self.assertIn(f'<option value="{visible_status}"', default_html)
            self.assertEqual(client.get('/warehouse', query_string={'status': visible_status}).status_code, 200)
        self.event(106, 'naprawa_szlif', 106, 'LT')
        self.db.execute("INSERT INTO lista_formowania_naprawy VALUES (1,106,'LT',106,'active','szlifiernia')")
        repair_html = client.get('/warehouse?status=repair').get_data(as_text=True)
        self.assertIn('<th>Miejsce naprawy</th>', repair_html)
        self.assertIn('<td>szlifiernia</td>', repair_html)
        self.assertNotIn('<th>Miejsce naprawy</th>', default_html)
        for removed_status in ('formed', 'cooling', 'qa_ok', 'qa_nok'):
            self.assertNotIn(f'<option value="{removed_status}"', default_html)
        self.assertEqual(client.get('/warehouse?page=0').status_code,400)

        # Entry context survives status and search submissions.
        for form_id in range(1,106):
            stage = 'shipment' if form_id % 2 == 0 else 'shimpment'
            self.event(form_id, stage, form_id, 'LT')
        self.event(103, 'shimpment-removed', 103, 'LT')
        self.db.execute("INSERT INTO lista_formowania_sn(id,produkt_id,prefix,sn) VALUES (117,1,'LT',117)")
        self.event(1, 'shipment', 117, 'LT')
        for source, endpoint, label in [('forming', '/foundry_office', 'Powrót do formowania'),
                                         ('', '/quality', 'Quality')]:
            entry = {'source': source} if source else {}
            for status in ('qa_received', 'shipment'):
                response = client.get('/warehouse', query_string=dict(entry, status=status, q='liebherr'))
                html = response.get_data(as_text=True)
                self.assertIn(f'href="{endpoint}">{label}</a>', html)
                self.assertIn(f'href="{endpoint}"><span data-feather="home" aria-hidden="true"></span> Home</a>', html)
                self.assertEqual('name="source" value="forming"' in html, bool(source))
            shipped_links = Links(); shipped_links.feed(html)
            self.assertFalse(shipped_links.pages)
            self.assertCountEqual(shipped_links.serials, [
                f'/quality?sn=LT-{sn}' for sn in (*range(1, 103), 117)
            ])
            self.assertEqual(html.count('<table '), 1)
            self.assertIn('Podsumowanie odlewów wysłanych', html)
            shipped_rows = html.split('<tbody>', 1)[1].split('</tbody>', 1)[0]
            self.assertEqual(shipped_rows.count('<tr>'), 2)
            serial_lines = shipped_rows.split('<div class="text-nowrap">')[1:]
            self.assertEqual(len(serial_lines), 102)
            self.assertTrue(any('sn=LT-1"' in line and 'sn=LT-117"' in line for line in serial_lines))
            self.assertIn('<td class="text-center">102</td><td class="text-center">103</td><td class="text-center">12,927</td>', html)


if __name__ == '__main__': unittest.main()
