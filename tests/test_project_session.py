"""Real App project resume checks with generated inputs only."""
import os
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
import fitz
from openpyxl import Workbook
from app import App
from ocr_project import Project
from project_session import capture,restore

class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)
        self.env=patch.dict(os.environ,{'LOCALAPPDATA':str(self.path/'local')});self.env.start()
        self.root=tk.Tk();self.root.withdraw();self.app=App(self.root)
        self.project=Project.create(self.path,'one')
        self.pdf=self.path/'synthetic.pdf'
        with fitz.open() as d:d.new_page().insert_text((30,40),'SYNTHETIC');d.save(self.pdf)
        self.xlsx=self.path/'synthetic.xlsx';wb=Workbook();ws=wb.active;ws.append(['반','번호','이름','학생코드']);ws.append(['1','1','SYNTHETIC','SYN-1']);wb.save(self.xlsx)
        self.app.load_pdf(str(self.pdf))
        with patch.object(App,'choose_roster_options',return_value=(None,None)):
            self.app.load_xlsx(str(self.xlsx))
    def tearDown(self):
        self.root.destroy();self.env.stop();self.temp.cleanup()
    def test_capture_restore_and_empty_project(self):
        self.app.selected=['SYN-1'];self.app.cut=.25;self.app.rules.cut=.25;self.app.reviewed={0}
        capture(self.app,self.project)
        self.app.clear_project_work();restore(self.app,self.project)
        self.assertEqual(self.app.selected,['SYN-1']);self.assertEqual(self.app.cut,.25)
        self.assertEqual(self.app.reviewed,set())
        restore(self.app,Project.create(self.path,'two'))
        self.assertIsNone(self.app.pdf);self.assertIsNone(self.app.roster);self.assertEqual(self.app.students,[])
    def test_restore_invalid_input_preserves_current(self):
        capture(self.app,self.project)
        with self.pdf.open('ab') as f:f.write(b' changed')
        before=self.app.pdf
        with self.assertRaises(ValueError):restore(self.app,self.project)
        self.assertEqual(self.app.pdf,before)

if __name__=='__main__':unittest.main()
