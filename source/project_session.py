"""Main anonymization workspace snapshot stored only in a local project."""
import copy
from dataclasses import asdict
from core import digest, fitz
from roster_codes import read_students
from work_session import unpack_rules

FIELDS = ('dpi','direction','output_mode','page_order','class_filter')

def capture(app, project):
    if app.busy:
        return
    snapshot=dict(pdf=app.pdf,roster=app.roster,pdf_hash=getattr(app,'pdf_hash',None),
        roster_hash=getattr(app,'roster_hash',None),roster_options=getattr(app,'roster_options',None),
        selected=list(app.selected),students=copy.deepcopy(app.students),code_dirty=app.code_dirty,
        candidate_order=list(app.candidate_order),candidate_excluded=sorted(app.candidate_excluded),
        excluded_ids=sorted(app.excluded_ids),rules=asdict(app.rules),
        ui={f:getattr(app,f).get() for f in FIELDS},page=app.page.get())
    for f in ('pdf','roster'):
        if snapshot[f]:snapshot[f]=project.ref(snapshot[f])
    if snapshot != project.data.get('legacy_state'):
        project.data['legacy_state']=snapshot
        project.save()

def restore(app, project):
    state=project.data.get('legacy_state')
    if not state:
        app.clear_project_work()
        return
    # Validate every reference before altering the active workspace.
    paths={f:str(project.resolve(state[f])) if state.get(f) else None for f in ('pdf','roster')}
    for f,p in paths.items():
        if p and digest(p)!=state.get(f+'_hash'):
            raise ValueError('프로젝트 입력이 변경되었습니다. 다시 등록·검수하십시오.')
    if paths['roster']:
        options=state.get('roster_options') or (None,None)
        read_students(paths['roster'],*options)
    count=0
    if paths['pdf']:
        with fitz.open(paths['pdf']) as doc:count=doc.page_count
    rules=unpack_rules(state['rules'],count)
    # Preflight succeeds before discarding the previous workspace.
    app.clear_project_work()
    if paths['pdf'] and not app.load_pdf(paths['pdf']):
        raise ValueError('프로젝트 PDF를 다시 열 수 없습니다.')
    if paths['roster']:
        app.roster=paths['roster'];app.roster_hash=state['roster_hash'];app.roster_options=state.get('roster_options')
    app.students=copy.deepcopy(state.get('students',[]));app.code_dirty=bool(state.get('code_dirty'))
    app.selected=list(state.get('selected',[]))
    app.candidate_order=list(state.get('candidate_order',[]));app.candidate_excluded=set(state.get('candidate_excluded',[]))
    app.excluded_ids=set(state.get('excluded_ids',[]))
    for f in FIELDS:
        if f in state.get('ui',{}):getattr(app,f).set(state['ui'][f])
    app.rules=rules;app.cut=app.rules.cut
    app.rebuild_students();app.refresh()
    if paths['pdf']:
        app.page.set(min(max(1,int(state.get('page',1))),app.count));app.show_page()
    # Prior preview confirmation is deliberately not restored: output requires
    # source pixels to be checked again after restart.
    app.reviewed.clear()
    app.status.set('프로젝트 작업을 복원했습니다. 출력 전 원본·결과 미리보기를 다시 확인하십시오.')
