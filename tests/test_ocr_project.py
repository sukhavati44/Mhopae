import copy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
import fitz
from openpyxl import Workbook,load_workbook
from ocr_project import Project,sha,settings,safe_name
from ocr_exchange import import_response,compare_responses

def pdf(path,text='SYNTHETIC ANSWER',pages=1):
    with fitz.open() as d:
        for _ in range(pages):
            with fitz.open() as source:
                source.new_page(width=300,height=400).insert_text((20,60),text)
                pix=source[0].get_pixmap()
            p=d.new_page(width=300,height=400);p.insert_image(p.rect,stream=pix.tobytes('png'))
        d.save(path)

class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.env=patch.dict(os.environ,{'LOCALAPPDATA':str(self.root/'local')});self.env.start()
        self.p=Project.create(self.root,'Synthetic')
    def tearDown(self):
        self.env.stop();self.tmp.cleanup()
    def approve(self,code='SYN-001',pages=1,items=None):
        p=self.p.folder('anonymized')/(code+'.pdf');pdf(p,pages=pages)
        return self.p.approve(p,code,['1','2'],page_items=items)
    def table(self,name='roster.xlsx',code='SYN-001'):
        p=self.root/name;w=Workbook();s=w.active;s.append(['반','번호','이름','학생코드']);s.append(['1','1','SYNTHETIC',code]);w.save(p);return p
    def activate(self,expected):
        data=copy.deepcopy(expected);data.update(actual_model=expected['model']+' synthetic fixture',complete=True)
        for item in data['items']:
            item.update(raw_text='SYNTHETIC',effective_text='SYNTHETIC',cancelled_text='',continuation='',certainty='confirmed',answer_state='answered',bbox=[.1,.1,.9,.4])
        path=self.root/(expected['round_id']+'.json');path.write_text(json.dumps(data),encoding='utf-8')
        record=import_response(path,self.p.folder('responses'),expected)
        self.p.data.setdefault('active_imports',{})[expected['batch_id']+'/'+expected['round_id']]=self.p.ref(Path(record['raw_path']).parent/'record.json')
        self.p.save();return record
    def test_create_recent_resume_and_collision(self):
        self.assertEqual(settings()['recent_projects'],[str(self.p.path)])
        self.assertEqual(Project(self.p.path).data,self.p.data)
        with self.assertRaises(FileExistsError):Project.create(self.root,'Synthetic')
        for name in ('../escape','CON','bad/dir','end.',''):
            with self.assertRaises(ValueError):safe_name(name)
    def test_preserving_input_and_deduplicate(self):
        p=self.root/'original.pdf';pdf(p,'SYNTHETIC PRIVATE HEADER')
        before=sha(p);r=self.p.register(p,'originals');r2=self.p.register(p,'originals')
        self.assertEqual(r,r2);self.assertEqual(sha(self.p.resolve(r['path'])),before);self.assertEqual(sha(p),before)
        shutil.copy2(p,self.p.folder('anonymized')/'bad.pdf')
        with self.assertRaises(ValueError):self.p.approve(self.p.folder('anonymized')/'bad.pdf','SYN-X',['1'])
    def test_folder_separation_sync_and_missing(self):
        for target in (self.p.folder('outbound'),self.p.folder('outbound')/'inside'):
            target.mkdir(exist_ok=True)
            with self.assertRaises(ValueError):self.p.change_folder('roster',target)
        synced=self.root/'OneDrive';synced.mkdir()
        with self.assertRaises(ValueError):Project.create(synced,'blocked')
        with self.assertRaises(ValueError):self.p.change_folder('roster',self.root/'missing')
        changed=self.root/'new-roster';changed.mkdir();self.p.change_folder('roster',changed)
        self.assertEqual(Project(self.p.path).folder('roster'),changed)
    def test_stale_project_does_not_overwrite(self):
        other=Project(self.p.path);self.p.data['note']='new';self.p.save()
        with self.assertRaises(ValueError):other.save()
        self.assertEqual(Project(self.p.path).data['note'],'new')
    def test_page_set_and_hash_pinning(self):
        r=self.approve(pages=2,items={'1':['1'], '2':['2.1','2.2']})
        b=self.p.make_batches(['Hydrogen','Sonnet'])[0]
        self.assertEqual(len(b['rounds'][0]['items']),3)
        self.assertEqual([i['page'] for i in b['rounds'][0]['items']],[1,2,2])
        folder=self.p.resolve(b['folder'])
        self.assertEqual(len(list(folder.glob('*.pdf'))),1)
        prompt=(folder/'r1_model_prompt.txt').read_text(encoding='utf-8')
        self.assertNotIn(str(self.root),prompt)
        self.assertNotIn('SYNTHETIC PRIVATE',prompt)
        self.assertEqual(sha(folder/(r['file_id']+'.pdf')),r['sha256'])
        with self.p.resolve(r['path']).open('ab') as f:f.write(b'changed')
        with self.assertRaises(ValueError):self.p.make_batches(['Hydrogen'])
    def test_max_ten_and_preserved_batches(self):
        for i in range(11):self.approve('SYN-'+str(i))
        b=self.p.make_batches(['Sonnet','Sonnet'])
        self.assertEqual([len(x['files']) for x in b],[10,1])
        c=self.p.make_batches(['Sonnet'])
        self.assertTrue(set(x['batch_id'] for x in b).isdisjoint(x['batch_id'] for x in c))
        self.assertTrue(all(self.p.resolve(x['folder']).is_dir() for x in b))
    def test_move_project_relative_files(self):
        r=self.approve();dest=self.root/'Moved';shutil.move(str(self.p.root),dest)
        p=Project(dest/'project.mhopae.json')
        self.assertEqual(sha(p.resolve(r['path'])),r['sha256'])
    def test_export_text_hold_and_pinned_table(self):
        table=self.table();rows=[dict(anonymous_id='SYN-001',item_id='1',effective_text='=HYPERLINK("https://invalid")',state='answered',confirmed=True),dict(anonymous_id='UNKNOWN',item_id='2',effective_text='+1+1',state='answered',confirmed=True)]
        output=self.p.export_named(table,rows);book=load_workbook(output,data_only=False)
        self.assertEqual(book.active['F2'].data_type,'s');self.assertEqual(book.active['F2'].value,rows[0]['effective_text'])
        self.assertEqual(book.active['H3'].value,'보류');self.assertEqual(book.active['I3'].value,'미등록 보류');book.close()
        with self.assertRaises(ValueError):self.p.export_named(table,rows,self.p.folder('outbound'))
        self.table(code='SYN-CHANGED')
        with self.assertRaises(ValueError):self.p.export_named(table,rows)
    def test_cancelled_history_and_unresolved_confirmation(self):
        self.approve();b=self.p.make_batches(['Hydrogen'])[0];r=self.activate(b['rounds'][0]);key=dict(b['rounds'][0]['items'][0],batch_id=b['batch_id']);source=r['import_id']
        self.p.record_edit(key,'','cancelled',True,source)
        self.p.record_edit(key,'visible','answered',True,source)
        self.assertEqual(len(Project(self.p.path).data['edits']),2)
        with self.assertRaises(ValueError):self.p.record_edit(key,'text','cancelled',True,source)
        with self.assertRaises(ValueError):self.p.record_edit(key,'','missing',True,source)
        with self.assertRaises(ValueError):self.p.record_edit(dict(key,item_id='FOREIGN'),'X','answered',True,source)
    def test_synthetic_full_exchange(self):
        self.approve();batch=self.p.make_batches(['Hydrogen','Sonnet'])[0]
        responses=[]
        sources=[]
        for expected in batch['rounds']:
            record=self.activate(expected);self.assertTrue(record['valid']);responses.append(record['data']);sources.append(record['import_id'])
        differences=compare_responses(*responses)
        self.assertFalse(any(x['content_conflict'] for x in differences))
        key=dict(batch['rounds'][0]['items'][0],batch_id=batch['batch_id'])
        self.p.record_edit(key,'TEACHER SYNTHETIC','answered',True,sources)
        result=self.p.export_named(self.table(),[dict(**key,effective_text='TEACHER SYNTHETIC',state='answered',confirmed=True)])
        self.assertTrue(result.is_file())
        wb=load_workbook(result);self.assertEqual(wb.active['H2'].value,'확정');wb.close()

    def test_stale_batch_no_side_effect(self):
        self.approve();stale=Project(self.p.path);self.p.save()
        before=list(self.p.folder('outbound').iterdir())
        with self.assertRaises(ValueError):stale.make_batches(['Hydrogen'])
        self.assertEqual(list(self.p.folder('outbound').iterdir()),before)

    def test_hidden_payload_and_metadata_blocked(self):
        path=self.p.folder('anonymized')/'hidden.pdf'
        with fitz.open() as d:
            page=d.new_page();page.insert_text((20,20),'SYNTHETIC PRIVATE HIDDEN',render_mode=3);d.save(path)
        with self.assertRaises(ValueError):self.p.approve(path,'SYN-X',['1'])
        path2=self.p.folder('anonymized')/'meta.pdf'
        with fitz.open() as d:
            d.new_page();d.set_metadata({'author':'SYNTHETIC PRIVATE'});d.save(path2)
        with self.assertRaises(ValueError):self.p.approve(path2,'SYN-X',['1'])

if __name__=='__main__':unittest.main()
