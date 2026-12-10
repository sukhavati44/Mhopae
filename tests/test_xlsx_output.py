"""Synthetic XLSX round trips, identity preservation and output-only formatting."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment
from roster_codes import read_students, save_code_table, issue_missing
from ocr_project import Project, sha
from xlsx_output import center_data_cell


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {'LOCALAPPDATA': str(self.root / 'local')})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def roster(self, numbers):
        path = self.root / 'input.xlsx'
        book = Workbook(); ws = book.active
        ws.append(['반', '번호', '이름', '학생코드'])
        for i, number in enumerate(numbers):
            ws.append(['1반', number, 'SYNTHETIC-' + str(i), 'KEEP-' + str(i)])
        book.save(path); book.close()
        return path

    def test_code_table_roundtrip_preserves_identity_and_source(self):
        path = self.roster([1, '2', '03', ' 9 ', 10, '11', '100', '0004'])
        before = sha(path); students = read_students(path); original = copy.deepcopy(students)
        issued, count = issue_missing(students)
        self.assertEqual(count, 0)
        out = save_code_table(issued, self.root / 'codes.xlsx')
        book = load_workbook(out, data_only=False); ws = book.active
        self.assertEqual([c.value for c in ws['B'][1:]], ['01','02','03','09','10','11','100','0004'])
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                self.assertEqual(cell.data_type, 's')
                self.assertEqual(cell.number_format, '@')
                self.assertEqual(cell.alignment.vertical, 'center')
                self.assertIsNone(cell.alignment.horizontal)
                self.assertIsNone(cell.alignment.wrap_text)
        self.assertEqual([ws.column_dimensions[c].width for c in 'ABCD'], [16,12,22,34])
        self.assertIsNone(ws['B1'].alignment.vertical)
        book.close()
        again = read_students(out)
        self.assertEqual([(s['code'],s['class'],int(s['number']),s['name']) for s in again],
                         [(s['code'],s['class'],int(s['number']),s['name']) for s in students])
        self.assertEqual(students, original); self.assertEqual(issued, original)
        self.assertEqual(sha(path), before)
        with self.assertRaises(FileExistsError): save_code_table(students, out)

    def test_normalized_collision_rejected_before_export_and_relink(self):
        project = Project.create(self.root, 'Synthetic')
        for numbers in ([1,'01'], ['01','001'], [' 1 ','1']):
            path = self.roster(numbers); before = sha(path)
            with self.assertRaises(ValueError): read_students(path)
            with self.assertRaises(ValueError): project.export_named(path, [])
            self.assertEqual(sha(path), before)
        rows = [dict(source_row=i+2, **{'class':'1반', 'number':n, 'name':'SYNTHETIC', 'code':'KEEP-'+str(i)})
                for i,n in enumerate(['1','01'])]
        with self.assertRaises(ValueError): save_code_table(rows, self.root/'bad.xlsx')
        self.assertFalse((self.root/'bad.xlsx').exists())

    def test_ocr_relinks_by_code_and_preserves_unregistered_hold(self):
        table = self.roster([1, '09', 10, '0002']); before = sha(table)
        project = Project.create(self.root, 'Synthetic')
        codes = ['KEEP-3','KEEP-0','UNKNOWN','KEEP-2','KEEP-1']
        rows = [dict(anonymous_id=c, item_id='1', effective_text='=1+1', state='answered', confirmed=False) for c in codes]
        original = copy.deepcopy(rows)
        for result in (project.export_named(table, rows), project.export_named(table, rows)):
            book = load_workbook(result, data_only=False); ws = book.active
            self.assertEqual([c.value for c in ws['C'][1:]], ['0002','01',None,'10','09'])
            self.assertEqual([c.value for c in ws['A'][1:]], codes)
            self.assertEqual(ws['D2'].value, 'SYNTHETIC-3')
            self.assertEqual(ws['D3'].value, 'SYNTHETIC-0')
            self.assertEqual(ws['I4'].value, '미등록 보류')
            self.assertEqual(ws['H4'].value, '보류')
            for row in ws.iter_rows(min_row=2):
                for cell in row:
                    self.assertEqual(cell.alignment.vertical, 'center')
                    self.assertIsNone(cell.alignment.horizontal)
                    self.assertIsNone(cell.alignment.wrap_text)
                    self.assertEqual(cell.number_format, '@')
                    if cell.value is not None: self.assertEqual(cell.data_type, 's')
            self.assertEqual(ws['F2'].value, '=1+1')
            self.assertIsNone(ws['C1'].alignment.vertical)
            self.assertEqual(len(ws.column_dimensions), 0)
            book.close()
        self.assertEqual(sha(table), before); self.assertEqual(rows, original)
        self.assertEqual(project.data['code_table'], {'sha256':before, 'version':1})

    def test_vertical_change_preserves_other_alignment_fields(self):
        book = Workbook(); cell = book.active['A1']
        cell.value = 'SYNTHETIC'
        cell.alignment = Alignment(horizontal='right',vertical='bottom',wrap_text=True,
                                   text_rotation=20,shrink_to_fit=True,indent=2)
        expected = copy.copy(cell.alignment); expected.vertical = 'center'
        center_data_cell(cell)
        path = self.root / 'alignment.xlsx'; book.save(path); book.close()
        check = load_workbook(path)
        self.assertEqual(check.active['A1'].alignment, expected)
        check.close()


if __name__ == '__main__': unittest.main()
