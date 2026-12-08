"""Synthetic Tk workflow checks; no student material or model requests."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
import fitz
from openpyxl import Workbook, load_workbook
from ocr_project import Project
from ocr_ui import ProjectWindow, parse_page_items
from ocr_exchange import ENVELOPE


class FakeApp:
    def __init__(self,root):
        self.root=root;self.current_project=None;self.pdf=None;self.roster=None
        self.saved=[];self.restored=[]
    def save_project_work(self):self.saved.append(self.current_project)
    def restore_project_work(self,project):
        self.restored.append((project,self.current_project));self.pdf=None;self.roster=None
    def load_pdf(self,path):self.pdf=path
    def load_xlsx(self,path):self.roster=path


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.dir=Path(self.temp.name)
        self.env=patch.dict(os.environ,{'LOCALAPPDATA':str(self.dir/'settings')});self.env.start()
        try:self.root=tk.Tk()
        except tk.TclError as exc:
            self.env.stop();self.temp.cleanup();self.skipTest(str(exc))
        self.root.withdraw();self.app=FakeApp(self.root);self.window=ProjectWindow(self.app)
        self.project=Project.create(self.dir,'synthetic')
        self.window.set_project(self.project);self.root.update()
    def tearDown(self):
        try:self.root.destroy()
        finally:self.env.stop();self.temp.cleanup()
    def pdf(self,name='anon.pdf',pages=1):
        path=self.project.folder('anonymized')/name
        doc=fitz.open()
        for i in range(pages):
            with fitz.open() as src:
                src.new_page().insert_text((50,80),f'SYNTHETIC ONLY {i+1}')
                pix=src[0].get_pixmap()
            page=doc.new_page();page.insert_image(page.rect,stream=pix.tobytes('png'))
        doc.save(path);doc.close();return path
    def approve_and_batch(self):
        path=self.pdf();self.project.approve(path,'SYNTH-001',['1'],page_items={'1':['1']})
        batch=self.project.make_batches(['Hydrogen','Sonnet'])[0]
        self.window.refresh_rounds();return batch
    def response(self,expected,text='alpha'):
        data={k:expected[k] for k in ENVELOPE};data.update(actual_model='Synthetic fixture',complete=True,items=[])
        for identity in expected['items']:
            item=dict(identity,raw_text=text,effective_text=text,cancelled_text='',continuation='',certainty='confirmed',answer_state='answered',bbox=[.1,.1,.8,.3]);data['items'].append(item)
        path=self.dir/(expected['round_id']+'-'+str(len(list(self.dir.glob('*.json'))))+'.json')
        path.write_text(json.dumps(data),encoding='utf-8');return path
    def activate(self,expected,text='alpha'):
        label=next(k for k,(_,e) in self.window.round_map.items() if e['round_id']==expected['round_id'])
        self.window.round_choice.set(label)
        path=self.response(expected,text)
        with patch('ocr_ui.filedialog.askopenfilename',return_value=str(path)),patch('ocr_ui.messagebox.askyesno',return_value=True):self.window.import_json()
        return path
    def select_first(self):
        iid=self.window.review_tree.get_children()[0];self.window.review_tree.selection_set(iid)
        self.window.select_result();self.root.update();return iid

    def test_project_switch_capture_before_bind_and_reopen_same_instance(self):
        self.app.pdf='old-local-input';old=self.project;new=Project.create(self.dir,'second')
        with patch('ocr_ui.messagebox.askyesno',return_value=True):self.window.set_project(new)
        self.assertEqual(self.app.saved,[old]);self.assertIs(self.app.restored[-1][1],old)
        self.assertIs(self.app.current_project,new);self.assertIsNone(self.app.pdf)
        other=ProjectWindow(self.app);self.assertIs(other.project,new);other.close()

    def test_approval_requires_all_pages_and_explicit_check(self):
        path=self.pdf(pages=2);w=self.window
        with patch('ocr_ui.filedialog.askopenfilename',return_value=str(path)):w.select_anonymous()
        w.anonymous_id.set('SYNTH-001');w.expected_text.insert('1.0','')
        w.expected_text.delete('1.0','end');w.expected_text.insert('1.0','1: 1,2\n2: 3')
        with self.assertRaises(ValueError):w.approve()
        w.privacy.set(True)
        with self.assertRaises(ValueError):w.approve()
        w.approval_view.move(1);w.approve()
        self.assertEqual(self.project.data['approved'][0]['page_items'],{'1':['1','2'],'2':['3']})

    def test_preview_change_blocks_approval(self):
        path=self.pdf();w=self.window
        with patch('ocr_ui.filedialog.askopenfilename',return_value=str(path)):w.select_anonymous()
        w.anonymous_id.set('SYNTH-001');w.expected_text.delete('1.0','end');w.expected_text.insert('1.0','1: 1')
        w.privacy.set(True)
        with path.open('ab') as f:f.write(b' changed')
        with self.assertRaises(ValueError):w.approve()
        self.assertFalse(w.privacy.get());self.assertEqual(self.project.data['approved'],[])

    def test_import_pixels_conflict_edit_filter_and_text_export(self):
        batch=self.approve_and_batch();w=self.window
        self.activate(batch['rounds'][0],'alpha');self.activate(batch['rounds'][1],'beta')
        self.assertEqual(len(w.results),1);self.assertTrue(next(iter(w.results.values()))['conflict'])
        self.select_first();self.assertIsNotNone(w.result_view.photo)
        w.edit_text.delete('1.0','end');w.edit_text.insert('1.0','=1+1');w.confirmed.set(True);w.save_edit()
        self.assertTrue(self.project.data['edits'][-1]['confirmed'])
        w.code_filter.set('missing');w.refresh_results();self.assertEqual(len(w.review_tree.get_children()),0)
        w.code_filter.set('');w.refresh_results();self.select_first()
        roster=self.dir/'synthetic-roster.xlsx';book=Workbook();ws=book.active
        ws.append(['학급','번호','이름','학생코드']);ws.append(['1','1','SYNTHETIC PERSON','SYNTH-001']);book.save(roster)
        with patch('ocr_ui.filedialog.askopenfilename',return_value=str(roster)),patch('ocr_ui.messagebox.showinfo'):w.export_named()
        output=next((self.dir/'settings/MHopae/private_exports').glob('*.xlsx'))
        wb=load_workbook(output,data_only=False);cells=[c for row in wb.active for c in row if c.value=='=1+1']
        self.assertEqual(len(cells),1);self.assertEqual(cells[0].data_type,'s');wb.close()

    def test_reread_rounds_and_changed_revision_invalidates_confirmation(self):
        batch=self.approve_and_batch();w=self.window
        for e in batch['rounds']:self.activate(e)
        self.select_first();w.confirmed.set(True);w.save_edit();self.select_first()
        w.reread(False);self.assertEqual(batch['rounds'][-1]['stage'],'blind')
        w.tabs.select(w.review_tab);self.select_first()
        with patch('ocr_ui.messagebox.askyesno',return_value=True):w.reread(True)
        self.assertEqual(batch['rounds'][-1]['stage'],'shared');self.assertIn('상호 결과 공개',w.worker_prompt())
        self.activate(batch['rounds'][0],'revised')
        row=next(iter(w.results.values()));self.assertTrue(row['stale_edit']);self.assertIsNone(row['edit'])

    def test_tampered_raw_and_pdf_are_blocked(self):
        batch=self.approve_and_batch();self.activate(batch['rounds'][0]);p=self.project
        record=p.resolve(next(iter(p.data['active_imports'].values())))
        raw=record.parent/'raw_response.bin';original=raw.read_bytes();raw.write_bytes(original+b' ')
        with self.assertRaisesRegex(ValueError,'원응답'):self.window.active_data()
        raw.write_bytes(original)
        pdf=p.resolve(batch['folder'])/(batch['files'][0]['file_id']+'.pdf');pdf.write_bytes(pdf.read_bytes()+b' ')
        with self.assertRaisesRegex(ValueError,'PDF'):self.window.worker_prompt()

    def test_expected_pages_reject_omission_duplicate(self):
        for value in ['1: 1','1: 1\n1: 2','1: 1,1\n2: 2','1: 1\n3: 2']:
            with self.assertRaises(ValueError):parse_page_items(value,2)


if __name__=='__main__':unittest.main()
