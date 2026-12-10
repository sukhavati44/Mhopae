"""Local project storage. Never sends data or invokes an OCR engine."""
import copy
import hashlib
import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
import fitz
from openpyxl import Workbook
from xlsx_output import student_number_text, center_data_cell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from roster_codes import read_students

ROLES = ('roster', 'originals', 'anonymized', 'outbound', 'responses', 'review')

def now():
    return datetime.now(timezone.utc).isoformat()

def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()

def local_home():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'MHopae'

def read_json(path):
    if Path(path).stat().st_size > 64 * 1024 * 1024:
        raise ValueError('프로젝트 파일 크기 제한을 초과했습니다.')
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temp.open('x', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)

def safe_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[\w가-힣][\w가-힣 .-]{0,79}', value) or value.endswith(('.', ' ')):
        raise ValueError('이름은 1~80자의 문자·숫자·공백·밑줄·하이픈으로 입력하십시오.')
    if value.upper().split('.')[0] in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(10)),*(f'LPT{i}' for i in range(10))}:
        raise ValueError('Windows 예약 이름은 사용할 수 없습니다.')
    return value

def check_pdf_payload(path, anonymous_id):
    """Accept raster answers and explicit anonymous labels, never hidden payloads.

    Visible handwriting still requires human privacy review. Foreign PDFs with
    arbitrary text/metadata must pass through the existing raster anonymizer.
    """
    from page_identity import read as read_identity
    compact=lambda s:''.join(s.split())
    with fitz.open(path) as doc:
        if doc.needs_pass or not doc.is_pdf or doc.embfile_count() or doc.get_xml_metadata():
            raise ValueError('암호화·첨부·XML 속성 PDF는 기존 비식별 도구에서 다시 출력하십시오.')
        if any(doc.metadata.get(k) for k in ('title','author','subject','keywords','creator','producer')):
            raise ValueError('문서 속성이 남아 있습니다. 기존 비식별 도구에서 새 PDF로 출력하십시오.')
        for page in doc:
            if list(page.annots() or []) or list(page.widgets() or []) or page.get_links():
                raise ValueError('주석·입력폼·링크가 남아 있습니다. 기존 비식별 도구에서 다시 출력하십시오.')
            allowed={compact(anonymous_id),''}
            try:
                ident=read_identity(page)
            except ValueError:
                ident=None
            if ident:
                if ident['student_code']!=anonymous_id:
                    raise ValueError('PDF 페이지의 익명코드와 승인 코드가 다릅니다.')
                allowed.add(compact(anonymous_id+'학급 '+ident['class']+'페이지순번 '+str(ident['page_order'])))
            if compact(page.get_text()) not in allowed:
                raise ValueError('익명 표지 외 텍스트층이 있습니다. 숨은 개인정보 방지를 위해 기존 비식별 도구에서 새 PDF로 출력하십시오.')
        for xref in range(1,doc.xref_length()):
            obj=doc.xref_object(xref,compressed=True)
            if re.search(r'/(JavaScript|JS|Launch|OpenAction|EmbeddedFiles|Filespec|RichMedia)\b',obj):
                raise ValueError('활성 콘텐츠 또는 첨부 참조 PDF는 전달할 수 없습니다.')

def sync_path(path):
    p = Path(path).resolve()
    roots = [Path(os.environ[k]).resolve() for k in ('OneDrive','OneDriveCommercial','OneDriveConsumer') if os.environ.get(k)]
    return any(p == r or p.is_relative_to(r) for r in roots) or any(x.casefold() in {'onedrive','google drive','googledrive','내 드라이브','my drive','dropbox'} for x in p.parts)

def settings():
    p = local_home() / 'settings.json'
    try:
        data = read_json(p)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def remember(project):
    data = settings()
    recent = [str(project.path)] + [p for p in data.get('recent_projects', []) if p != str(project.path)]
    data.update(recent_projects=recent[:12], default_root=str(project.root.parent))
    atomic_json(local_home() / 'settings.json', data)

class Project:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.root = self.path.parent
        self.data = read_json(self.path)
        if not isinstance(self.data,dict) or self.data.get('schema') != 'mhopae-project-1':
            raise ValueError('지원하지 않는 프로젝트입니다.')
        if sync_path(self.root):
            raise ValueError('프로젝트를 비동기화 로컬 폴더로 복사한 뒤 여십시오.')
        self.validate_roles()
        self._disk_hash = sha(self.path)

    @classmethod
    def create(cls, root, name):
        root = Path(root).resolve()
        if sync_path(root):
            raise ValueError('명단과 원본을 보관할 프로젝트는 비동기화 로컬 폴더에 만드십시오.')
        dest = root / safe_name(name)
        dest.mkdir(parents=True, exist_ok=False)
        for role in ROLES:
            (dest / role).mkdir()
        atomic_json(dest / 'project.mhopae.json', dict(schema='mhopae-project-1', project_id=uuid.uuid4().hex,
            name=name, created_at=now(), roles={r:r for r in ROLES}, inputs=[], approved=[], batches=[], edits=[]))
        project = cls(dest / 'project.mhopae.json')
        remember(project)
        return project

    def folder(self, role):
        p = Path(self.data['roles'][role])
        return (self.root / p).resolve() if not p.is_absolute() else p.resolve()

    def validate_roles(self):
        paths = [self.folder(r) for r in ROLES]
        for i, p in enumerate(paths):
            if sync_path(p):
                raise ValueError('프로젝트 역할 폴더는 비동기화 로컬 경로여야 합니다.')
            if any(p == q or p.is_relative_to(q) or q.is_relative_to(p) for q in paths[i+1:]):
                raise ValueError('역할 폴더는 서로 겹치거나 하위 폴더일 수 없습니다.')

    def save(self):
        self.check_current()
        self.data['updated_at'] = now()
        atomic_json(self.path, self.data)
        self._disk_hash = sha(self.path)

    def check_current(self):
        if sha(self.path) != self._disk_hash:
            raise ValueError('다른 창에서 프로젝트가 변경되었습니다. 다시 열어 주십시오.')
        self.validate_roles()

    def change_folder(self, role, path):
        if role not in ROLES:
            raise ValueError('알 수 없는 폴더 역할')
        new = Path(path).resolve()
        if not new.is_dir():
            raise ValueError('존재하는 폴더를 선택하십시오.')
        old = self.data['roles'][role]
        self.data['roles'][role] = str(new)
        try:
            self.validate_roles()
            # Existing registered files keep their own immutable location references.
            self.save()
        except Exception:
            self.data['roles'][role] = old
            raise

    def ref(self, path):
        p = Path(path).resolve()
        return str(p.relative_to(self.root)) if p.is_relative_to(self.root) else str(p)

    def resolve(self, ref):
        p = Path(ref)
        return (self.root / p).resolve() if not p.is_absolute() else p.resolve()

    def register(self, source, role):
        self.check_current()
        if role not in ('roster', 'originals'):
            raise ValueError('명단 또는 원본만 등록합니다.')
        source = Path(source).resolve()
        if source.suffix.lower() != ('.xlsx' if role == 'roster' else '.pdf'):
            raise ValueError('입력 확장자를 확인하십시오.')
        digest = sha(source)
        existing = next((r for r in self.data['inputs'] if r['sha256']==digest and r['role']==role), None)
        if existing:
            if sha(self.resolve(existing['path'])) != digest:
                raise ValueError('등록 사본이 변경되었습니다.')
            return existing
        folder = self.folder(role)
        if not folder.is_dir():
            raise ValueError('역할 폴더가 없습니다. 경로를 다시 지정하십시오.')
        dest = folder / (uuid.uuid4().hex[:12] + source.suffix.lower())
        with source.open('rb') as src, dest.open('xb') as dst:
            shutil.copyfileobj(src, dst)
        if sha(dest) != digest:
            raise ValueError('보존 사본의 해시 검증 실패')
        item = dict(role=role, path=self.ref(dest), original_name=source.name, sha256=digest, registered_at=now())
        self.data['inputs'].append(item)
        self.save()
        return item

    def approve(self, pdf, anonymous_id, items, page_ids=None, page_items=None):
        self.check_current()
        path = Path(pdf).resolve()
        if not path.is_relative_to(self.folder('anonymized')) or path.suffix.lower() != '.pdf':
            raise ValueError('비식별 출력 폴더 안의 PDF만 승인할 수 있습니다.')
        if any(sha(path)==r['sha256'] for r in self.data['inputs']):
            raise ValueError('등록 원본과 동일한 파일은 전달할 수 없습니다.')
        safe_name(anonymous_id)
        check_pdf_payload(path,anonymous_id)
        if not items or len(set(items)) != len(items) or any(not isinstance(x,str) or not x.strip() for x in items):
            raise ValueError('중복 없는 예상 세부 문항이 필요합니다.')
        with fitz.open(path) as doc:
            count = doc.page_count
        if count < 1:
            raise ValueError('빈 PDF')
        page_items = page_items or {str(p): list(items) for p in range(1,count+1)}
        if set(page_items) != {str(p) for p in range(1,count+1)}:
            raise ValueError('모든 페이지에 예상 문항을 지정하십시오.')
        from ocr_exchange import _identifier
        if any(not isinstance(values,list) or not values or any(not _identifier(v) for v in values)
               or len(set(values)) != len(values) for values in page_items.values()):
            raise ValueError('페이지별 문항 식별자가 잘못되었거나 중복되었습니다.')
        page_ids = page_ids or [anonymous_id] * count
        if len(page_ids)!=count or any(x != anonymous_id for x in page_ids):
            raise ValueError('한 승인 파일은 한 익명코드의 페이지로 구성하십시오.')
        if any(r['anonymous_id'].casefold()==anonymous_id.casefold() for r in self.data['approved']):
            raise ValueError('이미 승인한 코드입니다. 기존 승인을 해제한 뒤 다시 등록하십시오.')
        row = dict(file_id=uuid.uuid4().hex[:16], path=self.ref(path), anonymous_id=anonymous_id,
            pages=count, items=list(items), page_items=copy.deepcopy(page_items), sha256=sha(path), approved_at=now())
        self.data['approved'].append(row)
        self.save()
        return row

    def make_batches(self, models):
        self.check_current()
        from ocr_exchange import produce_model_prompt
        if models not in (['Hydrogen'], ['Sonnet'], ['Hydrogen','Hydrogen'], ['Sonnet','Sonnet'], ['Hydrogen','Sonnet']):
            raise ValueError('지원하지 않는 판독 조합')
        approved = copy.deepcopy(self.data['approved'])
        if not approved:
            raise ValueError('승인된 비식별 파일이 없습니다.')
        for r in approved:
            if not self.resolve(r['path']).is_relative_to(self.folder('anonymized')):
                raise ValueError('승인 파일 경로가 비식별 폴더 밖입니다. 경로 변경 후 재승인하십시오.')
            if sha(self.resolve(r['path']))!=r['sha256']:
                raise ValueError('승인 이후 PDF가 변경되었습니다. 다시 검수하십시오.')
        result=[]
        for offset in range(0,len(approved),10):
            group=approved[offset:offset+10]
            batch_id=uuid.uuid4().hex[:16]
            folder=self.folder('outbound')/batch_id
            folder.mkdir(exist_ok=False)
            manifest=[]
            for r in group:
                dest=folder/(r['file_id']+'.pdf')
                with self.resolve(r['path']).open('rb') as src, dest.open('xb') as dst:
                    shutil.copyfileobj(src,dst)
                if sha(dest)!=r['sha256']:
                    raise ValueError('전달 사본 검증 실패')
                manifest.append({key:r[key] for key in ('file_id','anonymous_id','pages','items','sha256')})
            rounds=[]
            for index,model in enumerate(models,1):
                expected=dict(schema_version='mhopae-ocr-1',project_id=self.data['project_id'],batch_id=batch_id,
                    round_id=f'r{index}',model=model,items=[dict(file_id=r['file_id'],anonymous_id=r['anonymous_id'],page=p,item_id=i) for r in group for p in range(1,r['pages']+1) for i in r.get('page_items',{}).get(str(p),r['items'])])
                atomic_json(folder/f'r{index}_expected.json',expected)
                (folder/f'r{index}_model_prompt.txt').write_text(produce_model_prompt(expected),encoding='utf-8')
                rounds.append(expected)
            batch=dict(batch_id=batch_id,folder=self.ref(folder),rounds=rounds,files=manifest,created_at=now())
            self.data['batches'].append(batch);result.append(batch)
            # Save each completed batch before starting the next. An interrupted
            # partially copied directory has no manifest and is not a valid batch.
            self.save()
            atomic_json(folder/'manifest.json',dict(files=manifest,batch_id=batch_id))
        self.save()
        return result

    def record_edit(self, key, effective_text, state, confirmed, source_import):
        self.check_current()
        imports=self.item_imports(key)
        claimed=set(source_import if isinstance(source_import,list) else [source_import])
        if not imports or claimed!=imports:
            raise ValueError('현재 활성 판독의 문항·출처가 아닙니다. 결과를 새로 불러오십시오.')
        if state not in ('answered','blank','cancelled','unreadable','missing','location_conflict'):
            raise ValueError('답안 상태 오류')
        if state in ('blank','cancelled','missing') and effective_text:
            raise ValueError('빈칸·전체 취소의 유효 답안은 비워 두십시오.')
        if confirmed and state in ('unreadable','missing','location_conflict'):
            raise ValueError('판독불가·누락·위치 충돌은 보류 상태로 저장하십시오.')
        entry=dict(edit_id=uuid.uuid4().hex,key=copy.deepcopy(key),effective_text=effective_text,state=state,
                   confirmed=bool(confirmed),source_import=source_import,at=now())
        self.data['edits'].append(entry);self.save();return entry

    def item_imports(self,key):
        from ocr_exchange import item_key, import_response
        batch=next((b for b in self.data['batches'] if b['batch_id']==key.get('batch_id')),None)
        if not batch:return set()
        imports=set()
        for expected in batch['rounds']:
            if item_key(key) not in {item_key(i) for i in expected['items']}:continue
            ref=self.data.get('active_imports',{}).get(batch['batch_id']+'/'+expected['round_id'])
            if not ref:continue
            path=self.resolve(ref)
            if not path.is_relative_to(self.folder('responses')):
                raise ValueError('원응답 기록 경로가 회수 폴더 밖입니다.')
            record=read_json(path);raw=path.parent/'raw_response.bin'
            if sha(raw)!=record.get('sha256'):
                raise ValueError('보존 원응답이 변경되었습니다.')
            verified=import_response(raw,self.folder('responses'),expected)
            if not verified['valid']:raise ValueError('활성 판독 규격 오류')
            imports.add(verified['import_id'])
        return imports

    def export_named(self, code_table, rows, destination=None):
        self.check_current()
        code_table=Path(code_table).resolve()
        digest=sha(code_table)
        pinned=self.data.get('code_table')
        if pinned and pinned['sha256']!=digest:
            raise ValueError('고정한 코드표와 해시가 다릅니다. 별도 프로젝트로 검수하십시오.')
        students=read_students(code_table)
        if sha(code_table)!=digest:
            raise ValueError('코드표를 읽는 동안 파일이 변경되었습니다. 다시 확인하십시오.')
        lookup={s['code']:s for s in students if s['code']}
        if len(lookup)!=len(students):
            raise ValueError('코드표에 미발급 코드가 있습니다.')
        destination=Path(destination or local_home()/'private_exports').resolve()
        if sync_path(destination) or any(destination==self.folder(r) or destination.is_relative_to(self.folder(r)) for r in ('outbound','anonymized','responses')):
            raise ValueError('실명 출력은 비동기화 로컬 전용 폴더에 저장하십시오.')
        destination.mkdir(parents=True,exist_ok=True)
        path=destination/('review_'+uuid.uuid4().hex[:12]+'.xlsx')
        book=Workbook();ws=book.active;ws.title='검수 결과'
        ws.append(['익명코드','학급','번호','이름','문항','유효답','상태','확정','연결상태'])
        for r in rows:
            s=lookup.get(r['anonymous_id'],{})
            fields=('file_id','anonymous_id','page','item_id')
            match=lambda k:all(k.get(f)==r.get(f) and r.get(f) is not None for f in fields)
            expected=any(match(i) for b in self.data['batches'] for run in b['rounds'] for i in run['items'])
            latest=next((e for e in reversed(self.data['edits']) if match(e['key']) and e['key'].get('batch_id')==r.get('batch_id')),None)
            current_imports=self.item_imports(r)
            previous_imports=set(latest['source_import'] if isinstance(latest['source_import'],list) else [latest['source_import']]) if latest else set()
            confirmed=bool(s and expected and latest and latest['confirmed'] and r.get('confirmed') and current_imports and previous_imports==current_imports
                and latest['effective_text']==r['effective_text'] and latest['state']==r['state']
                and r['state'] not in ('unreadable','missing','location_conflict'))
            link_state='미등록 보류' if not s else ('예상 항목 없음 보류' if not expected else '연결')
            values=[r['anonymous_id'],s.get('class',''),student_number_text(s.get('number','')),s.get('name',''),r['item_id'],r['effective_text'],r['state'],'확정' if confirmed else '보류',link_state]
            ws.append(['']*len(values))
            for cell,value in zip(ws[ws.max_row],values):
                cell.value=ILLEGAL_CHARACTERS_RE.sub('',str(value));cell.data_type='s';cell.number_format='@'
                center_data_cell(cell)
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        with path.open('xb') as f:
            book.save(f)
        self.data['code_table']=dict(sha256=digest,version=pinned.get('version',1) if pinned else 1)
        self.save()
        return path
