"""Declarative scenario packages: validate/import data, never execute uploaded code."""
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import zipfile
from maslab.app.registry import RegistryError

MAX_FILES=2000
MAX_BYTES=2*1024**3
FORBIDDEN_SUFFIXES={'.py','.pyc','.sh','.command','.exe','.dll','.so','.dylib','.key','.pem','.p12'}
FORBIDDEN_NAMES={'.env','credentials.json','agent-keys.json','state.json','tools.sock'}


def safe_path(value):
    if not isinstance(value,str) or not value or '\\' in value or '\x00' in value or ':' in value or len(value)>1024:
        raise RegistryError('文件路径必须是包内的相对 POSIX 路径')
    parts=value.split('/')
    if any(p in ('','.','..') or p.startswith('.') and p!='.keep' for p in parts):
        raise RegistryError('不允许绝对路径、隐藏文件或路径穿越: '+value)
    path=PurePosixPath(value)
    if path.is_absolute() or path.as_posix()!=value:
        raise RegistryError('不规范的包内路径: '+value)
    if path.suffix.lower() in FORBIDDEN_SUFFIXES or path.name.lower() in FORBIDDEN_NAMES:
        raise RegistryError('不允许上传可执行代码或凭据文件: '+value)
    return path


def stream_hash(file):
    h=sha256()
    with file.open('rb') as reader:
        for block in iter(lambda:reader.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def load_manifest(template):
    path=template/'scenario.json'
    if not path.is_file():raise RegistryError('上传包根目录缺少 scenario.json')
    if path.stat().st_size>1024*1024:raise RegistryError('场景清单不能超过 1 MiB')
    try:manifest=json.loads(path.read_text(encoding='utf-8'))
    except (ValueError,UnicodeError) as exc:raise RegistryError('场景清单不是有效 UTF-8 JSON') from exc
    allowed={'schema_version','id','version','title','description','license','config','files','outputs'}
    if not isinstance(manifest,dict) or set(manifest)-allowed:raise RegistryError('场景清单存在未知字段')
    if manifest.get('schema_version')!='1.0':raise RegistryError('仅支持场景包 schema_version 1.0')
    if not isinstance(manifest.get('id'),str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,39}',manifest['id']):
        raise RegistryError('场景 id 必须为 1–40 位小写字母、数字、下划线或短横线，以字母开头')
    if not isinstance(manifest.get('version'),str) or not re.fullmatch(r'(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})',manifest['version']):
        raise RegistryError('version 必须为 major.minor.patch，每段 0–999')
    for key in ('title','description','license'):
        if not isinstance(manifest.get(key),str) or not manifest[key].strip():raise RegistryError(key+' 必须是非空文本')
    if not isinstance(manifest.get('config'),dict):raise RegistryError('config 必须是对象')
    for key in ('agents','groups','channels','tasks'):
        if not isinstance(manifest['config'].get(key,[]),list):raise RegistryError('config.'+key+' 必须是列表')
    files=manifest.get('files');outputs=manifest.get('outputs')
    if not isinstance(files,list) or len(files)>MAX_FILES:raise RegistryError('files 必须是列表，最多 2000 项')
    if not isinstance(outputs,list) or not outputs:raise RegistryError('outputs 必须声明至少一个产物目录')
    return manifest


def validate_package(template):
    template=Path(template)
    if template.is_symlink():raise RegistryError('场景包不允许符号链接')
    manifest=load_manifest(template);declared={};total=0
    for entry in manifest['files']:
        if not isinstance(entry,dict) or set(entry)!={'path','size_bytes','sha256','role'}:raise RegistryError('files 项必须包含 path/size_bytes/sha256/role')
        name=str(safe_path(entry['path']))
        if name=='scenario.json' or name in declared:raise RegistryError('重复文件或清单自引用: '+name)
        if entry['role'] not in {'input','documentation'}:raise RegistryError('文件 role 只支持 input/documentation')
        if type(entry['size_bytes']) is not int or entry['size_bytes']<0:raise RegistryError('size_bytes 必须是非负整数')
        if not isinstance(entry['sha256'],str) or not re.fullmatch('[0-9a-f]{64}',entry['sha256']):raise RegistryError('sha256 必须为 64 位小写十六进制')
        total+=entry['size_bytes']
        if total>MAX_BYTES:raise RegistryError('展开后数据总量不能超过 2 GiB')
        declared[name]=entry
    actual=set()
    for path in template.rglob('*'):
        if path.is_symlink():raise RegistryError('场景包不允许符号链接')
        name=str(path.relative_to(template));safe_path(name)
        if not path.is_dir() and not path.is_file():raise RegistryError('场景包不允许特殊文件')
        if path.is_file() and name!='scenario.json':actual.add(name)
    if actual!=set(declared):raise RegistryError('文件清单不一致，缺少或存在未声明文件: '+str(sorted(actual^set(declared))))
    for name,entry in declared.items():
        file=template/name
        if file.stat().st_size!=entry['size_bytes'] or stream_hash(file)!=entry['sha256']:raise RegistryError('文件大小或 SHA-256 不匹配: '+name)
        parts=PurePosixPath(name).parts
        if parts[0] not in {'public','groups','channels'} and name!='README.md':raise RegistryError('资料应放 public/、groups/ 或 channels/；根目录仅可另放 README.md')
    outputs_seen=set()
    for item in manifest['outputs']:
        if not isinstance(item,dict) or set(item)!={'path','description'} or not isinstance(item['description'],str):raise RegistryError('outputs 项必须包含 path/description')
        name=str(safe_path(item['path']));parts=PurePosixPath(name).parts
        if name in outputs_seen or parts[0] not in {'public','groups','channels'} or len(parts)<2:raise RegistryError('产物目录必须在共享作用域内，且不得重复')
        if parts[0]=='groups' and (len(parts)<3 or parts[1] not in manifest['config'].get('groups',[])):raise RegistryError('产物引用未知 Group')
        if parts[0]=='channels' and (len(parts)<3 or parts[1] not in [c.get('name') for c in manifest['config'].get('channels',[]) if isinstance(c,dict)]):raise RegistryError('产物引用未知 Channel')
        outputs_seen.add(name)
        if any(p==name or p.startswith(name+'/') for p in declared):raise RegistryError('产物目录必须为空，不能预先填入文件')
        if (template/name).exists() and not (template/name).is_dir():raise RegistryError('产物路径不是目录')
    config=manifest['config']
    if not config.get('agents') or not config.get('tasks'):raise RegistryError('任务型场景包至少需要一个 Agent 和一个 Task')
    if len(config.get('agents',[]))>50 or len(config.get('tasks',[]))>256 or len(config.get('groups',[]))>32 or len(config.get('channels',[]))>64:raise RegistryError('场景超过 v1 Group/Agent/Channel/Task 数量限制')
    values=list(config.get('groups',[]))+[i.get('name') for k in ('agents','channels') for i in config.get(k,[]) if isinstance(i,dict)]
    if any(not isinstance(v,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,31}',v) for v in values):raise RegistryError('Group/Agent/Channel 名称必须为 1–32 位字母、数字、下划线或短横线，以字母开头')
    for agent in config.get('agents',[]):
        if isinstance(agent,dict) and isinstance(agent.get('role',''),str) and len(agent.get('role','').encode())>4096:raise RegistryError('单个 Agent 角色说明不能超过 4 KiB')
    for task in config.get('tasks',[]):
        if isinstance(task,dict) and isinstance(task.get('title'),str) and len(task['title'].encode())>256:raise RegistryError('Task 标题不能超过 256 字节')
        if isinstance(task,dict) and isinstance(task.get('instruction'),str) and len(task['instruction'].encode())>64*1024:raise RegistryError('单个任务说明不能超过 64 KiB')
    # Complete config/reference validation is shared with load_scenario, without exec.
    return manifest


def catalog_key(manifest):return manifest['id']+'-v'+manifest['version'].replace('.','_')


def import_zip(archive,destination):
    from maslab.app.scenario import load_scenario
    destination=Path(destination);destination.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.scenario-upload-',dir=destination) as temp:
        stage=Path(temp)/'package';stage.mkdir(mode=0o700)
        with zipfile.ZipFile(archive) as z:
            infos=z.infolist()
            if len(infos)>MAX_FILES+100 or sum(i.file_size for i in infos)>MAX_BYTES+1024*1024:raise RegistryError('ZIP 文件数量或展开大小超限')
            seen=set();folded=set()
            for info in infos:
                raw=info.filename.rstrip('/') if info.is_dir() else info.filename
                path=safe_path(raw);name=str(path)
                if name in seen or name.casefold() in folded:raise RegistryError('ZIP 存在重复或大小写冲突路径')
                seen.add(name);folded.add(name.casefold())
                mode=info.external_attr>>16
                if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0,stat.S_IFREG,stat.S_IFDIR):raise RegistryError('ZIP 不能包含符号链接或特殊文件')
                if info.flag_bits&1:raise RegistryError('不接受加密 ZIP')
                target=stage/name
                if info.is_dir():target.mkdir(parents=True,exist_ok=True);continue
                target.parent.mkdir(parents=True,exist_ok=True)
                count=0
                with z.open(info) as src,target.open('xb') as dst:
                    for block in iter(lambda:src.read(1024*1024),b''):
                        count+=len(block)
                        if count>info.file_size:raise RegistryError('ZIP 实际文件大小超限')
                        dst.write(block)
                if count!=info.file_size:raise RegistryError('ZIP 实际文件大小不一致')
        manifest=validate_package(stage)
        # Reuse all ordinary Group/Channel/Task checks; uploaded Python is forbidden.
        load_scenario(stage,allow_python=False)
        for item in manifest['outputs']:(stage/item['path']).mkdir(parents=True,exist_ok=True)
        target=destination/catalog_key(manifest)
        if target.exists():raise RegistryError('该场景版本已经存在；请提交新版本，不覆盖已有模板')
        stage.rename(target)
        return target
