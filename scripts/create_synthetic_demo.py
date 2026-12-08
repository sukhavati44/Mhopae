"""Create a local demonstration project; all identities and responses are synthetic.

Usage: python scripts/create_synthetic_demo.py <non-synced-local-parent>
Does not invoke OCR, access a server, or use student data. Refuses overwrite.
"""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from ocr_project import Project
from ocr_exchange import import_response
from core import fitz,make_pdf
from page_identity import identity,write
from openpyxl import Workbook

def create(parent):
    project=Project.create(parent,'SyntheticDemo')
    fixture=project.root/'synthetic_inputs';fixture.mkdir()
    raw=fixture/'synthetic-original.pdf';table=fixture/'synthetic-roster.xlsx'
    wb=Workbook();ws=wb.active;ws.append(['반','번호','이름','학생코드']);ws.append(['1','1','SYNTHETIC PERSON','SYN-001']);wb.save(table)
    with fitz.open() as doc:
        for num,answer in [(1,'ALPHA'),(2,'BETA (cancelled) -> GAMMA')]:
            p=doc.new_page(width=450,height=600)
            p.insert_text((35,35),'SYNTHETIC PRIVATE HEADER - REMOVE')
            p.insert_text((35,160),f'QUESTION {num}',fontsize=16)
            p.draw_rect((25,180,420,320),color=(.2,.2,.2))
            p.insert_text((40,230),answer,fontsize=18)
        doc.save(raw)
    project.register(raw,'originals');project.register(table,'roster')
    anonymous=project.folder('anonymized')/'synthetic-answer.pdf'
    with fitz.open(raw) as source,fitz.open() as dest:
        for i,page in enumerate(source):
            data=make_pdf(page,'SYN-001',.18,150,metadata=identity('SYN-001','1',i+1))
            with fitz.open(stream=data,filetype='pdf') as item:dest.insert_pdf(item)
            write(dest[-1],identity('SYN-001','1',i+1))
        dest.save(anonymous)
    project.approve(anonymous,'SYN-001',['1','2'],page_items={'1':['1'],'2':['2']})
    batch=project.make_batches(['Hydrogen','Sonnet'])[0]
    for n,expected in enumerate(batch['rounds']):
        response=json.loads(json.dumps(expected));response.update(actual_model=expected['model']+' SYNTHETIC FIXTURE (not model output)',complete=True)
        for row in response['items']:
            text=('ALPHA' if n==0 else 'ALPNA') if row['page']==1 else 'GAMMA'
            row.update(raw_text=text,effective_text=text,cancelled_text='BETA' if row['page']==2 else '',continuation='',certainty='shape' if n else 'confirmed',answer_state='answered',bbox=[.04,.2,.96,.65])
        path=fixture/(expected['round_id']+'.json');path.write_text(json.dumps(response,indent=2),encoding='utf-8')
        record=import_response(path,project.folder('responses'),expected)
        project.data.setdefault('active_imports',{})[batch['batch_id']+'/'+expected['round_id']]=project.ref(Path(record['raw_path']).parent/'record.json')
    project.save();return project

if __name__=='__main__':
    if len(sys.argv)!=2:raise SystemExit('Provide a local parent directory; synthetic project will be created there.')
    print(create(sys.argv[1]).path)
