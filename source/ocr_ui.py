"""Local project and external OCR handoff/review interface. No model calls."""
import copy
import json
import uuid
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import fitz
from PIL import Image, ImageTk
from ocr_project import Project, ROLES, settings, remember, local_home, read_json, atomic_json, sha
from ocr_exchange import import_response, validate_response, produce_model_prompt, produce_reread_prompt, item_key

ROLE_LABELS = {'roster':'명단·코드표', 'originals':'원본 PDF', 'anonymized':'비식별 PDF',
               'outbound':'외부 전달 묶음', 'responses':'판독 원응답', 'review':'검수·이력'}
STATE_LABELS = {'answered':'답안 있음','blank':'빈칸','cancelled':'전체 취소','unreadable':'판독 불가',
                'missing':'답안 누락','location_conflict':'문항 위치 충돌'}


def parse_page_items(text, pages):
    """Explicit page-specific expected questions; no inferred answer positions."""
    result = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        if ':' not in line:
            raise ValueError('쪽번호: 문항, 문항 형식으로 입력하십시오. 예: 1: 1, 2.1, 2.2')
        page, values = line.split(':', 1)
        try:
            page = int(page.strip())
        except ValueError:
            raise ValueError('쪽번호는 숫자여야 합니다.')
        items = [x.strip() for x in values.split(',') if x.strip()]
        if not 1 <= page <= pages or str(page) in result or not items or len(items) != len(set(items)):
            raise ValueError('쪽번호 범위·중복·빈 문항을 확인하십시오.')
        result[str(page)] = items
    if set(result) != {str(i) for i in range(1, pages + 1)}:
        raise ValueError('모든 페이지의 예상 문항을 지정하십시오.')
    return result


class PDFView(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.path = None
        self.page = 0
        self.pages = 0
        self.bbox = None
        self.zoom = 1.0
        self.photo = None
        self.visited = set()
        bar = ttk.Frame(self); bar.pack(fill='x')
        for text, command in [('◀',lambda:self.move(-1)),('▶',lambda:self.move(1)),('−',lambda:self.scale(.8)),('+',lambda:self.scale(1.25)),('전체 페이지',self.full)]:
            ttk.Button(bar,text=text,command=lambda fn=command:self.safe_action(fn),width=9 if text=='전체 페이지' else 3).pack(side='left',padx=2)
        self.label = ttk.Label(self,text='이미지 없음'); self.label.pack(fill='x',padx=6)
        frame=ttk.Frame(self);frame.pack(fill='both',expand=True)
        self.canvas=tk.Canvas(frame,background='#e6e6e6',highlightthickness=0)
        y=ttk.Scrollbar(frame,orient='vertical',command=self.canvas.yview)
        x=ttk.Scrollbar(frame,orient='horizontal',command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        y.pack(side='right',fill='y');x.pack(side='bottom',fill='x');self.canvas.pack(fill='both',expand=True)

    def safe_action(self,fn):
        try:fn()
        except Exception as exc:messagebox.showerror('원본 이미지 확인',str(exc),parent=self.winfo_toplevel())

    def show(self,path,page=1,bbox=None):
        self.path=Path(path);self.page=page-1;self.bbox=bbox;self.zoom=1.0
        self.source_sha=sha(self.path)
        self.visited=set()
        self.render()

    def render(self):
        if not self.path:return
        if sha(self.path)!=self.source_sha:
            self.visited.clear()
            raise ValueError('미리보기 중 PDF가 변경되었습니다. 다시 선택해 전 페이지를 검수하십시오.')
        with fitz.open(self.path) as doc:
            self.pages=len(doc)
            if not 0<=self.page<self.pages:raise ValueError('이미지 쪽번호 오류')
            page=doc[self.page];rect=page.rect
            self.visited.add(self.page)
            clip=None
            if self.bbox:
                # Generous margins retain handwriting extending beyond an answer box.
                a,b,c,d=self.bbox
                clip=fitz.Rect(max(0,a-.07)*rect.width,max(0,b-.06)*rect.height,
                               min(1,c+.07)*rect.width,min(1,d+.06)*rect.height)
            target_width=max(180,self.canvas.winfo_width()-24)
            factor=min(4,max(.4,target_width/(clip.width if clip else rect.width)))*self.zoom
            pix=page.get_pixmap(matrix=fitz.Matrix(factor,factor),clip=clip,alpha=False)
            image=Image.frombytes('RGB',[pix.width,pix.height],pix.samples)
        self.photo=ImageTk.PhotoImage(image)
        self.canvas.delete('all');self.canvas.create_image(0,0,anchor='nw',image=self.photo)
        self.canvas.configure(scrollregion=(0,0,image.width,image.height))
        self.canvas.xview_moveto(0);self.canvas.yview_moveto(0)
        self.label.configure(text=f'{self.page+1}/{self.pages}쪽 · '+('문항 주변' if self.bbox else '전체'))

    def move(self,delta):
        if self.path and 0<=self.page+delta<self.pages:
            self.page+=delta;self.bbox=None;self.render()

    def scale(self,factor):
        if self.path:
            self.zoom=max(.3,min(3,self.zoom*factor));self.render()

    def full(self):
        self.bbox=None;self.render()


class ProjectWindow:
    def __init__(self,app):
        self.app=app
        self.top=tk.Toplevel(app.root);self.top.title('무명호패 · 프로젝트와 OCR 검수')
        self.top.geometry('1180x820');self.top.minsize(1000,700)
        self.project=None;self.selected_pdf=None;self.selected_pages=0
        self.results={};self.round_map={};self.current_key=None
        self.status=tk.StringVar(value='새 프로젝트를 만들거나 기존 프로젝트를 여십시오.')
        ttk.Label(self.top,textvariable=self.status,wraplength=1120,padding=8).pack(fill='x')
        self.tabs=ttk.Notebook(self.top);self.tabs.pack(fill='both',expand=True,padx=8,pady=4)
        self.project_tab=ttk.Frame(self.tabs,padding=10);self.approval_tab=ttk.Frame(self.tabs,padding=10)
        self.exchange_tab=ttk.Frame(self.tabs,padding=10);self.review_tab=ttk.Frame(self.tabs,padding=8)
        for frame,label in [(self.project_tab,'1 프로젝트·입력'),(self.approval_tab,'2 비식별 검증·승인'),(self.exchange_tab,'3 전달·결과 회수'),(self.review_tab,'4 원본 대조·교사 검수')]:self.tabs.add(frame,text=label)
        self.build_project();self.build_approval();self.build_exchange();self.build_review()
        self.top.protocol('WM_DELETE_WINDOW',self.close)
        self.recent.configure(values=settings().get('recent_projects',[]))
        if settings().get('recent_projects'):self.recent.set(settings()['recent_projects'][0])
        if getattr(app,'current_project',None):
            self.set_project(app.current_project,restore=False)

    def guard(self,fn):
        try:return fn()
        except Exception as exc:
            self.status.set(str(exc));messagebox.showerror('작업 확인',str(exc),parent=self.top)

    def button(self,parent,text,fn,**kw):
        widget=ttk.Button(parent,text=text,command=lambda:self.guard(fn),**kw);widget.pack(side='left',padx=3,pady=3);return widget

    def need(self):
        if not self.project:raise ValueError('프로젝트를 먼저 여십시오.')
        return self.project

    def text_box(self,parent,height=5):
        frame=ttk.Frame(parent);frame.pack(fill='both',expand=True)
        text=tk.Text(frame,height=height,wrap='word',undo=True)
        scroll=ttk.Scrollbar(frame,command=text.yview);text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y');text.pack(fill='both',expand=True)
        return text

    def copy(self,text):
        self.top.clipboard_clear();self.top.clipboard_append(text);self.top.update_idletasks()
        self.status.set('클립보드에 복사했습니다.')

    def build_project(self):
        bar=ttk.Frame(self.project_tab);bar.pack(fill='x')
        self.button(bar,'새 프로젝트',self.new_project);self.button(bar,'프로젝트 열기',self.open_project)
        self.recent=ttk.Combobox(bar,width=58,state='readonly');self.recent.pack(side='left',padx=5)
        self.button(bar,'최근 작업 재개',lambda:self.load_project(self.recent.get()))
        self.paths=ttk.Treeview(self.project_tab,columns=('role','path'),show='headings',height=6)
        self.paths.heading('role',text='역할');self.paths.heading('path',text='저장 경로')
        self.paths.column('role',width=170,stretch=False);self.paths.column('path',width=750)
        self.paths.pack(fill='x',pady=8)
        bar=ttk.Frame(self.project_tab);bar.pack(fill='x')
        self.button(bar,'선택 역할 경로 변경',self.change_path);self.button(bar,'선택 폴더 열기',self.open_role)
        ttk.Label(self.project_tab,text='원본은 복사 보존합니다. 명단·코드표와 원본 PDF를 먼저 등록하십시오. 기존 수동 작업도 계속 사용할 수 있습니다.',wraplength=1050).pack(anchor='w',pady=8)
        bar=ttk.Frame(self.project_tab);bar.pack(fill='x')
        self.button(bar,'명단 XLSX 등록',lambda:self.register('roster'));self.button(bar,'원본 PDF 등록',lambda:self.register('originals'))
        self.button(bar,'선택 자료를 비식별 도구에서 열기',self.load_legacy)
        self.inputs=ttk.Treeview(self.project_tab,columns=('role','name','hash'),show='headings',height=9)
        for col,label,width in [('role','구분',130),('name','등록 파일',400),('hash','보존 사본 SHA-256',450)]:
            self.inputs.heading(col,text=label);self.inputs.column(col,width=width)
        self.inputs.pack(fill='both',expand=True,pady=6)
        ttk.Label(self.project_tab,text='자동 저장: 등록·승인·회수·교사 수정 때마다 프로젝트에 저장됩니다. 비식별화 도구의 기존 작업 저장도 그대로 사용할 수 있습니다.',wraplength=1050).pack(anchor='w')

    def new_project(self):
        dialog=tk.Toplevel(self.top);dialog.title('새 프로젝트');dialog.transient(self.top)
        panel=ttk.Frame(dialog,padding=16);panel.pack(fill='both',expand=True)
        name=tk.StringVar();root=tk.StringVar(value=settings().get('default_root',str(local_home()/'projects')))
        ttk.Label(panel,text='프로젝트 이름').grid(row=0,column=0,sticky='w',pady=5)
        entry=ttk.Entry(panel,textvariable=name,width=45);entry.grid(row=0,column=1,columnspan=2,sticky='ew')
        ttk.Label(panel,text='기본 저장 루트').grid(row=1,column=0,sticky='w',pady=5)
        ttk.Entry(panel,textvariable=root,width=58).grid(row=1,column=1,sticky='ew')
        def browse():
            chosen=filedialog.askdirectory(parent=dialog,title='비동기화 로컬 루트',initialdir=root.get())
            if chosen:root.set(chosen)
        ttk.Button(panel,text='변경',command=browse).grid(row=1,column=2,padx=5)
        ttk.Label(panel,text='최근 루트를 자동 사용합니다. 이름만 입력하고 만들 수 있습니다.\n명단·원본·비식별·전달·회수 폴더는 프로젝트 안에 분리됩니다.').grid(row=2,column=0,columnspan=3,sticky='w',pady=10)
        def create():
            if not root.get().strip():raise ValueError('비동기화 로컬 저장 루트를 지정하십시오.')
            self.set_project(Project.create(root.get().strip(),name.get().strip()))
            dialog.destroy()
        ttk.Button(panel,text='프로젝트 만들기',command=lambda:self.guard(create)).grid(row=3,column=1,sticky='e')
        ttk.Button(panel,text='취소',command=dialog.destroy).grid(row=3,column=2,padx=5)
        panel.columnconfigure(1,weight=1);entry.focus_set()

    def open_project(self):
        path=filedialog.askopenfilename(parent=self.top,title='프로젝트 열기',filetypes=[('프로젝트','*.mhopae.json')])
        if path:self.load_project(path)

    def load_project(self,path):
        if not path:raise ValueError('최근 프로젝트가 없습니다. 프로젝트 열기를 사용하십시오.')
        self.set_project(Project(path))

    def set_project(self,project,restore=True):
        old=getattr(self.app,'current_project',None)
        if restore and old is not project:
            if (getattr(self.app,'pdf',None) or getattr(self.app,'roster',None)) and not messagebox.askyesno('프로젝트 전환','현재 비식별 작업을 보존하고 선택한 프로젝트로 전환합니까?',parent=self.top):return
            if old and hasattr(self.app,'save_project_work'):self.app.save_project_work()
            if hasattr(self.app,'restore_project_work'):
                self.app.restore_project_work(project)
            elif hasattr(self.app,'clear_project_work'):
                self.app.clear_project_work()
        self.project=project;self.app.current_project=project;remember(project)
        self.app.project_output_folder=str(project.folder('anonymized'))
        self.app.ocr_project=project
        self.current_key=None;self.selected_pdf=None;self.privacy.set(False)
        self.recent.configure(values=settings().get('recent_projects',[]));self.recent.set(str(project.path))
        self.refresh_project();self.refresh_approvals();self.refresh_rounds();self.refresh_results()
        self.status.set(f"프로젝트: {project.data['name']} · {project.root}")

    def refresh_project(self):
        p=self.need();self.paths.delete(*self.paths.get_children());self.inputs.delete(*self.inputs.get_children())
        for role in ROLES:self.paths.insert('', 'end',iid=role,values=(ROLE_LABELS[role],str(p.folder(role))))
        for i,r in enumerate(p.data['inputs']):self.inputs.insert('','end',iid=str(i),values=(ROLE_LABELS[r['role']],r['original_name'],r['sha256']))

    def change_path(self):
        p=self.need();selection=self.paths.selection()
        if not selection:raise ValueError('변경할 역할을 선택하십시오.')
        role=selection[0];path=filedialog.askdirectory(parent=self.top,initialdir=str(p.folder(role)),title='새 역할 폴더 선택')
        if path:
            p.change_folder(role,path);self.refresh_project();self.app.project_output_folder=str(p.folder('anonymized'))
            self.status.set('역할 경로를 변경했습니다. 기존 등록 사본은 이동하지 않습니다.')

    def open_role(self):
        import os
        p=self.need();selection=self.paths.selection()
        if not selection:raise ValueError('폴더 역할을 선택하십시오.')
        path=p.folder(selection[0])
        if not path.is_dir():raise ValueError('폴더가 없습니다. 경로를 변경하십시오.')
        os.startfile(str(path))

    def register(self,role):
        p=self.need();ext='*.xlsx' if role=='roster' else '*.pdf'
        paths=filedialog.askopenfilenames(parent=self.top,title=ROLE_LABELS[role]+' 등록',filetypes=[('입력',ext)])
        for path in paths:p.register(path,role)
        self.refresh_project();self.status.set(f'{len(paths)}개 입력을 보존 복사했습니다.')

    def load_legacy(self):
        p=self.need();selection=self.inputs.selection()
        if not selection:raise ValueError('등록한 명단 또는 원본을 선택하십시오.')
        row=p.data['inputs'][int(selection[0])];path=p.resolve(row['path'])
        if sha(path)!=row['sha256']:raise ValueError('보존 사본이 변경되었습니다.')
        self.app.project_output_folder=str(p.folder('anonymized'))
        if row['role']=='roster':self.app.load_xlsx(str(path))
        else:self.app.load_pdf(str(path))
        self.app.root.lift()

    def build_approval(self):
        split=ttk.Panedwindow(self.approval_tab,orient='horizontal');split.pack(fill='both',expand=True)
        left=ttk.Frame(split,width=390);right=ttk.Frame(split);split.add(left,weight=0);split.add(right,weight=1)
        bar=ttk.Frame(left);bar.pack(fill='x');self.button(bar,'비식별 PDF 선택',self.select_anonymous)
        self.pdf_label=ttk.Label(left,text='선택한 PDF 없음',wraplength=380);self.pdf_label.pack(fill='x',pady=6)
        ttk.Label(left,text='익명코드 (한 파일은 한 학생)').pack(anchor='w')
        self.anonymous_id=tk.StringVar();ttk.Entry(left,textvariable=self.anonymous_id).pack(fill='x')
        ttk.Label(left,text='페이지별 예상 문항 · 예: 1: 1, 2.1, 2.2\n각 페이지를 한 줄씩 입력합니다.').pack(anchor='w',pady=5)
        self.expected_text=self.text_box(left,5)
        self.privacy=tk.BooleanVar(value=False)
        ttk.Checkbutton(left,text='모든 쪽의 개인정보 제거·코드·페이지 대응 확인',variable=self.privacy).pack(anchor='w',pady=8)
        bar=ttk.Frame(left);bar.pack(fill='x');self.button(bar,'확인한 PDF 승인',self.approve);self.button(bar,'선택 승인 해제',self.revoke)
        self.approvals=ttk.Treeview(left,columns=('id','pages'),show='headings',height=7)
        self.approvals.heading('id',text='승인 익명코드');self.approvals.heading('pages',text='쪽수')
        self.approvals.column('id',width=255);self.approvals.column('pages',width=60)
        self.approvals.pack(fill='both',expand=True,pady=6)
        self.approval_view=PDFView(right);self.approval_view.pack(fill='both',expand=True)

    def select_anonymous(self):
        p=self.need();path=filedialog.askopenfilename(parent=self.top,initialdir=str(p.folder('anonymized')),filetypes=[('비식별 PDF','*.pdf')])
        if not path:return
        path=Path(path).resolve()
        if not path.is_relative_to(p.folder('anonymized')):raise ValueError('프로젝트의 비식별 출력 폴더 안에서 선택하십시오.')
        with fitz.open(path) as doc:self.selected_pages=len(doc)
        self.approval_view.show(path);self.selected_pdf=path;self.privacy.set(False)
        self.pdf_label.configure(text=f'{path.name} · {self.selected_pages}쪽')
        self.expected_text.delete('1.0','end');self.expected_text.insert('1.0','\n'.join(f'{i}: ' for i in range(1,self.selected_pages+1)))

    def approve(self):
        p=self.need()
        if not self.selected_pdf or not self.privacy.get():raise ValueError('원본 이미지를 보고 개인정보·ID·페이지 대응을 확인한 뒤 체크하십시오.')
        if sha(self.selected_pdf)!=self.approval_view.source_sha:
            self.privacy.set(False);self.approval_view.visited.clear()
            raise ValueError('미리보기 이후 PDF가 변경되었습니다. 파일을 다시 선택하십시오.')
        if len(self.approval_view.visited)!=self.selected_pages:raise ValueError('모든 페이지를 이미지로 연 뒤 승인하십시오. ◀/▶ 버튼으로 페이지를 이동합니다.')
        page_items=parse_page_items(self.expected_text.get('1.0','end'),self.selected_pages)
        all_items=list(dict.fromkeys(i for items in page_items.values() for i in items))
        p.approve(self.selected_pdf,self.anonymous_id.get().strip(),all_items,page_items=page_items)
        self.privacy.set(False);self.refresh_approvals();self.status.set('비식별 전달 허용 목록에 등록했습니다.')

    def refresh_approvals(self):
        self.approvals.delete(*self.approvals.get_children())
        for r in self.need().data['approved']:self.approvals.insert('','end',iid=r['file_id'],values=(r['anonymous_id'],r['pages']))

    def revoke(self):
        p=self.need();selected=set(self.approvals.selection())
        if not selected:raise ValueError('해제할 승인을 선택하십시오.')
        p.data['approved']=[r for r in p.data['approved'] if r['file_id'] not in selected]
        p.save();self.refresh_approvals();self.status.set('향후 전달 승인을 해제했습니다. 이미 만든 묶음과 원응답은 보존됩니다.')

    def build_exchange(self):
        bar=ttk.Frame(self.exchange_tab);bar.pack(fill='x')
        self.model=tk.StringVar(value='Hydrogen');self.mode=tk.StringVar(value='단일 판독')
        ttk.Combobox(bar,textvariable=self.model,values=['Hydrogen','Sonnet'],state='readonly',width=15).pack(side='left',padx=3)
        ttk.Combobox(bar,textvariable=self.mode,values=['단일 판독','독립 이중 판독','이종 교차 판독'],state='readonly',width=20).pack(side='left',padx=3)
        self.button(bar,'새 전달 묶음 만들기',self.make_batches)
        ttk.Label(self.exchange_tab,text='최대 10파일씩 새 묶음을 만듭니다. 앱은 모델을 호출하지 않습니다. 독립 회차마다 새 채팅을 사용하고 실제 모델을 확인하십시오.',wraplength=1050).pack(anchor='w',pady=10)
        bar=ttk.Frame(self.exchange_tab);bar.pack(fill='x')
        self.round_choice=ttk.Combobox(bar,state='readonly',width=62);self.round_choice.pack(side='left',padx=3)
        self.round_choice.bind('<<ComboboxSelected>>',lambda e:self.guard(self.show_prompt))
        self.button(bar,'모델용 지시 복사',lambda:self.copy(self.model_prompt()))
        self.button(bar,'작업자용 지시 복사',lambda:self.copy(self.worker_prompt()))
        self.prompt_text=self.text_box(self.exchange_tab,14)
        bar=ttk.Frame(self.exchange_tab);bar.pack(fill='x')
        self.button(bar,'이 회차 JSON 불러오기',self.import_json)
        self.button(bar,'선택 묶음 폴더 열기',self.open_batch)
        self.import_status=tk.StringVar(value='원응답은 성공·실패와 무관하게 보존합니다. 검증 통과 후 사용할 회차를 명시적으로 선택합니다.')
        ttk.Label(self.exchange_tab,textvariable=self.import_status,wraplength=1050).pack(fill='x',pady=8)

    def make_batches(self):
        p=self.need();model=self.model.get()
        models=[model] if self.mode.get()=='단일 판독' else ([model,model] if self.mode.get()=='독립 이중 판독' else ['Hydrogen','Sonnet'])
        batches=p.make_batches(models);self.refresh_rounds();self.status.set(f'새 묶음 {len(batches)}개 생성. 각 회차 지시를 따로 복사하십시오.')

    def refresh_rounds(self):
        self.round_map={}
        for batch in self.need().data['batches']:
            for expected in batch['rounds']:
                label=f"{batch['batch_id']} / {expected['round_id']} / {expected['model']} · {len(expected['items'])}항목"
                self.round_map[label]=(batch,expected)
        self.round_choice.configure(values=list(self.round_map))
        if self.round_map:self.round_choice.set(next(reversed(self.round_map)));self.show_prompt()

    def selected_round(self):
        self.need()
        if self.round_choice.get() not in self.round_map:raise ValueError('전달 묶음과 회차를 선택하십시오.')
        batch,expected=self.round_map[self.round_choice.get()]
        self.verify_batch(batch)
        return batch,expected

    def verify_batch(self,batch):
        p=self.need();folder=p.resolve(batch['folder'])
        for f in batch['files']:
            path=folder/(f['file_id']+'.pdf')
            if sha(path)!=f['sha256']:raise ValueError('전달 묶음의 PDF가 승인 후 변경되었습니다. 다시 검증하십시오.')

    def model_prompt(self):
        batch,expected=self.selected_round()
        path=self.need().resolve(batch['folder'])/(expected['round_id']+'_model_prompt.txt')
        return path.read_text(encoding='utf-8') if path.exists() else produce_model_prompt(expected)

    def worker_prompt(self):
        batch,expected=self.selected_round();p=self.need();folder=p.resolve(batch['folder'])
        files='\n'.join(str(folder/(r['file_id']+'.pdf')) for r in batch['files'])
        stage='상호 결과 공개 재판독' if expected.get('stage')=='shared' else '독립 판독'
        return (f"로컬 작업자 전용 지시 — 이 경로 목록은 모델 채팅에 붙이지 않습니다.\n"
                f"지정 모델: {expected['model']} / 회차: {expected['round_id']}\n"
                f"방식: {stage}\n"
                f"승인 PDF만 첨부 (원본·명단·코드표·프로젝트 파일 금지):\n{files}\n"
                f"예상 항목: {len(expected['items'])}\n"
                f"원응답 저장 폴더: {p.folder('responses')}\n"
                f"원응답 파일: result_{batch['batch_id']}_{expected['round_id']}.json\n"
                f"새 채팅에서 해당 모델용 지시와 승인 PDF를 제공합니다. {stage} 방식으로 진행합니다. 실제 표시 모델·시각 입력을 확인하고 불가능하면 대체하지 않습니다. 원응답을 UTF-8 JSON 파일로 보존한 뒤 해당 회차로 불러옵니다.")

    def show_prompt(self):
        text=self.model_prompt();self.prompt_text.configure(state='normal');self.prompt_text.delete('1.0','end');self.prompt_text.insert('1.0',text);self.prompt_text.configure(state='disabled')

    def open_batch(self):
        import os
        batch,_=self.selected_round();os.startfile(str(self.need().resolve(batch['folder'])))

    def import_json(self):
        p=self.need();batch,expected=self.selected_round()
        path=filedialog.askopenfilename(parent=self.top,filetypes=[('JSON 원응답','*.json'),('모든 파일','*.*')])
        if not path:return
        record=import_response(path,p.folder('responses'),expected)
        if not record['valid']:
            self.import_status.set('회수 보류: '+ '\n'.join(record['errors'][:8]));return
        self.import_status.set(f"검증 통과 · {len(record['data']['items'])}항목 · "+('동일 원응답 재수입' if record.get('duplicate') else '신규 원응답'))
        if messagebox.askyesno('검수 회차 선택','검증을 통과했습니다. 이 응답을 해당 회차의 검수 결과로 사용합니까? 이전 응답은 보존됩니다.',parent=self.top):
            key=batch['batch_id']+'/'+expected['round_id']
            p.data.setdefault('active_imports',{})[key]=p.ref(Path(record['raw_path']).parent/'record.json')
            p.save();self.refresh_results();self.tabs.select(self.review_tab)

    def build_review(self):
        bar=ttk.Frame(self.review_tab);bar.pack(fill='x')
        self.code_filter=tk.StringVar();self.item_filter=tk.StringVar();self.review_filter=tk.StringVar(value='전체')
        ttk.Label(bar,text='익명코드').pack(side='left');ttk.Entry(bar,textvariable=self.code_filter,width=17).pack(side='left',padx=3)
        ttk.Label(bar,text='문항').pack(side='left');ttk.Entry(bar,textvariable=self.item_filter,width=12).pack(side='left',padx=3)
        ttk.Combobox(bar,textvariable=self.review_filter,values=['전체','충돌','불확실·미확정','표본 (매 10번째)'],state='readonly',width=20).pack(side='left',padx=3)
        self.button(bar,'필터 적용',self.refresh_results);self.button(bar,'실명 연결 XLSX',self.export_named)
        self.review_tree=ttk.Treeview(self.review_tab,columns=('code','page','item','status'),show='headings',height=5,selectmode='extended')
        for c,t,w in [('code','익명코드',200),('page','쪽',50),('item','세부 문항',110),('status','검수 상태',650)]:
            self.review_tree.heading(c,text=t);self.review_tree.column(c,width=w)
        self.review_tree.pack(fill='x',pady=5)
        self.review_tree.bind('<<TreeviewSelect>>',lambda e:self.guard(self.select_result))
        split=ttk.Panedwindow(self.review_tab,orient='horizontal');split.pack(fill='both',expand=True)
        self.result_view=PDFView(split);right=ttk.Frame(split);split.add(self.result_view,weight=1);split.add(right,weight=1)
        self.result_text=self.text_box(right,8)
        ttk.Label(right,text='교사 유효답 수정 (원응답은 보존)').pack(anchor='w',pady=3)
        self.edit_text=self.text_box(right,3)
        controls=ttk.Frame(right);controls.pack(fill='x')
        self.edit_state=tk.StringVar(value='answered');self.edit_state_label=tk.StringVar(value=STATE_LABELS['answered']);self.confirmed=tk.BooleanVar(value=False)
        state_box=ttk.Combobox(controls,textvariable=self.edit_state_label,values=list(STATE_LABELS.values()),state='readonly',width=18)
        state_box.pack(side='left');state_box.bind('<<ComboboxSelected>>',lambda e:self.edit_state.set(next(k for k,v in STATE_LABELS.items() if v==self.edit_state_label.get())))
        ttk.Checkbutton(controls,text='교사 확정',variable=self.confirmed).pack(side='left',padx=3)
        self.button(controls,'수정·확정 저장',self.save_edit)
        bar=ttk.Frame(right);bar.pack(fill='x')
        self.button(bar,'선택 독립 재판독',lambda:self.reread(False));self.button(bar,'선택 결과 공개 재판독',lambda:self.reread(True))

    def active_data(self):
        p=self.need();active=[]
        expected_map={b['batch_id']+'/'+e['round_id']:(b,e) for b in p.data['batches'] for e in b['rounds']}
        for key,ref in p.data.get('active_imports',{}).items():
            if key not in expected_map:raise ValueError('활성 회차에 대응하는 지시서가 없습니다.')
            batch,expected=expected_map[key];record_path=p.resolve(ref)
            if not record_path.is_relative_to(p.folder('responses')):raise ValueError('원응답 기록은 회수 폴더 안에 있어야 합니다.')
            saved=read_json(record_path);raw_path=record_path.parent/'raw_response.bin'
            if sha(raw_path)!=saved.get('sha256'):raise ValueError('보존 원응답이 변경되었습니다. 기존 기록을 보존하고 새 파일로 재수입하십시오.')
            self.verify_batch(batch)
            # Raw bytes, not cached parsed JSON, are the authority on every reload.
            record=import_response(record_path.parent/'raw_response.bin',p.folder('responses'),expected)
            if not record['valid']:raise ValueError('활성 원응답 검증 실패: '+ '; '.join(record['errors'][:3]))
            active.append((batch,expected,record))
        return active

    def collect_results(self):
        rows={}
        for batch,expected,record in self.active_data():
            for item in record['data']['items']:
                key=(batch['batch_id'],)+item_key(item)
                row=rows.setdefault(key,dict(batch=batch,key=dict(batch_id=batch['batch_id'],**{k:item[k] for k in ('file_id','anonymous_id','page','item_id')}),versions=[]))
                row['versions'].append(dict(item=item,model=record['data']['actual_model'],round=expected['round_id'],import_id=record['import_id'],response=record['data']))
        for key,row in rows.items():
            items=[v['item'] for v in row['versions']]
            content={(i['raw_text'],i['effective_text'],i['cancelled_text'],i['continuation'],i['answer_state']) for i in items}
            row['conflict']=len(content)>1
            row['confidence_only']=len(content)==1 and len({i['certainty'] for i in items})>1
            row['uncertain']=any(i['certainty']!='confirmed' or i['answer_state'] in ('unreadable','missing','location_conflict') for i in items)
            row['edit']=next((e for e in reversed(self.need().data['edits']) if e['key']==row['key']),None)
            row['stale_edit']=bool(row['edit'] and set(row['edit'].get('source_import',[]))!={v['import_id'] for v in row['versions']})
            if row['stale_edit']:row['edit']=None
        return rows

    def refresh_results(self):
        if not self.project:return
        self.results=self.collect_results();self.review_tree.delete(*self.review_tree.get_children());self.visible_keys={}
        for n,(key,row) in enumerate(sorted(self.results.items())):
            identity=row['key'];edit=row['edit'];mode=self.review_filter.get()
            if self.code_filter.get().strip() not in identity['anonymous_id'] or self.item_filter.get().strip() not in identity['item_id']:continue
            if mode=='충돌' and not row['conflict']:continue
            if mode=='불확실·미확정' and edit and edit['confirmed']:continue
            if mode=='표본 (매 10번째)' and n%10:continue
            flags=[]
            if row['conflict']:flags.append('판독 충돌')
            if row['confidence_only']:flags.append('확신도만 다름')
            if row['uncertain']:flags.append('불확실')
            if row['stale_edit']:flags.append('검수 이후 판독 변경 · 재검수')
            flags.append('교사 확정' if edit and edit['confirmed'] else '미확정')
            iid=str(n);self.visible_keys[iid]=key
            self.review_tree.insert('','end',iid=iid,values=(identity['anonymous_id'],identity['page'],identity['item_id'],' · '.join(flags)))

    def select_result(self):
        selected=self.review_tree.selection()
        if not selected:return
        self.current_key=self.visible_keys[selected[0]];row=self.results[self.current_key];identity=row['key']
        batch=row['batch'];p=self.need();file=next(f for f in batch['files'] if f['file_id']==identity['file_id'])
        path=p.resolve(batch['folder'])/(identity['file_id']+'.pdf')
        if sha(path)!=file['sha256']:raise ValueError('전달 원본 픽셀이 승인 해시와 다릅니다.')
        bboxes=[v['item'].get('bbox') for v in row['versions'] if v['item'].get('bbox')]
        bbox=[min(b[0] for b in bboxes),min(b[1] for b in bboxes),max(b[2] for b in bboxes),max(b[3] for b in bboxes)] if bboxes else None
        self.result_view.show(path,identity['page'],bbox)
        sections=[]
        for v in row['versions']:
            i=v['item'];sections.append(f"{v['round']} / {v['model']}\n원문: {i['raw_text']}\n유효답: {i['effective_text']}\n취소 글자: {i['cancelled_text']}\n상태: {STATE_LABELS[i['answer_state']]} / {i['certainty']}\n이어쓰기: {i['continuation']}")
        edits=[e for e in p.data['edits'] if e['key']==identity]
        if edits:sections.append('수정 이력\n'+'\n'.join(f"{e['at']} · {e['effective_text']} · {e['state']} · {'확정' if e['confirmed'] else '보류'}" for e in edits))
        self.result_text.configure(state='normal');self.result_text.delete('1.0','end');self.result_text.insert('1.0','\n\n'.join(sections));self.result_text.configure(state='disabled')
        edit=row['edit'];first=row['versions'][0]['item']
        self.edit_text.delete('1.0','end');self.edit_text.insert('1.0',edit['effective_text'] if edit else first['effective_text'])
        self.edit_state.set(edit['state'] if edit else first['answer_state']);self.edit_state_label.set(STATE_LABELS[self.edit_state.get()]);self.confirmed.set(bool(edit and edit['confirmed']))

    def save_edit(self):
        if self.current_key not in self.results:raise ValueError('검수할 문항을 선택하십시오.')
        row=self.results[self.current_key]
        self.need().record_edit(row['key'],self.edit_text.get('1.0','end-1c'),self.edit_state.get(),self.confirmed.get(),[v['import_id'] for v in row['versions']])
        self.refresh_results();self.status.set('교사 수정과 확정 상태를 이력에 저장했습니다.')

    def reread(self,shared):
        p=self.need();selection=self.review_tree.selection()
        if not selection:raise ValueError('재판독할 문항을 선택하십시오. Ctrl/Shift로 여러 문항 선택 가능.')
        rows=[self.results[self.visible_keys[i]] for i in selection]
        batches={r['key']['batch_id'] for r in rows}
        if len(batches)!=1:raise ValueError('한 묶음의 문항만 함께 선택하십시오.')
        batch=rows[0]['batch'];base=batch['rounds'][0]
        ids=[{k:r['key'][k] for k in ('file_id','anonymous_id','page','item_id')} for r in rows]
        model=self.model.get();new=copy.deepcopy(base);new.update(round_id='re-'+uuid.uuid4().hex[:8],model=model,items=ids,stage='shared' if shared else 'blind')
        disclosed=list({v['import_id']:v['response'] for r in rows for v in r['versions']}.values()) if shared else None
        if shared and not messagebox.askyesno('상호 결과 공개','선택한 이전 판독을 공개합니다. 이 결과는 독립 판독 성능으로 집계하지 않습니다. 진행합니까?',parent=self.top):return
        prompt=produce_reread_prompt(new,ids,disclosed)
        folder=p.resolve(batch['folder']);atomic_json(folder/(new['round_id']+'_expected.json'),new)
        (folder/(new['round_id']+'_model_prompt.txt')).write_text(prompt,encoding='utf-8')
        batch['rounds'].append(new);p.save();self.refresh_rounds();self.copy(prompt);self.tabs.select(self.exchange_tab)

    def export_named(self):
        p=self.need()
        if not self.results:raise ValueError('검수할 결과가 없습니다.')
        path=filedialog.askopenfilename(parent=self.top,title='로컬 실명 코드표 XLSX 선택',initialdir=str(p.folder('roster')),filetypes=[('코드표','*.xlsx')])
        if not path:return
        rows=[]
        for row in self.results.values():
            e=row['edit'];i=row['versions'][0]['item'];identity=row['key']
            rows.append(dict(**identity,effective_text=e['effective_text'] if e else i['effective_text'],state=e['state'] if e else i['answer_state'],confirmed=bool(e and e['confirmed'])))
        dest=p.export_named(path,rows)
        self.status.set(f'실명 자료 로컬 저장: {dest}')
        messagebox.showinfo('XLSX 저장',f'비동기화 로컬 전용 폴더에 저장했습니다.\n{dest}',parent=self.top)

    def close(self):
        if self.project:self.guard(self.project.save)
        self.top.destroy()
