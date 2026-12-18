"""Incremental, redacted Codex session snapshots. Python 3.10+, Windows."""
import hashlib, json, os, re, sys, tempfile, msvcrt
from pathlib import Path


MASK = '[REDACTED]'
RULES = [
    r'(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)',
    r'(?i)\b(?:Bearer|Basic)\s+[\w.+/=~-]+',
    r'(?i)\b(?:sk-[\w-]{10,}|gh[pousr]_[\w-]{10,}|github_pat_[\w-]+|AKIA[A-Z0-9]{16}|eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+)',
    r'(?im)(?:cookie|authorization)\s*:\s*[^\r\n]+',
    r'(?i)https?://[^/\s:@]+:[^/\s@]+@',
    r'''(?i)(?:[\w-]*(?:api[_-]?key|token|password|passwd|secret|authorization|cookie|private[_-]?key)|密码|密钥|令牌)["']?\s*(?:[:=：]\s*|\s+)(?:"(?:\\.|[^"\\])*"|'[^']*'|[^\s,;&"']+)''',
]

def clean(value):
    text = str(value).replace('\\"','"')
    for rule in RULES:
        text = re.sub(rule, MASK, text)
    return text

def digest(data):
    return hashlib.sha256(data).hexdigest()

def publish(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close(); tmp.unlink(missing_ok=True); raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

def event(p, limit):
    kind = p.get('type')
    if kind == 'message' and p.get('role') in ('user','assistant'):
        items = p.get('content') or []
        text = items if isinstance(items,str) else '\n'.join(str(x.get('text') or x.get('input_text') or x.get('output_text') or '') for x in items if isinstance(x,dict))
        if text.strip():
            return 'message', '### '+p['role']+' '+clean(p.get('phase') or '')+'\n\n'+clean(text)
    elif kind in ('function_call','custom_tool_call','function_call_output','custom_tool_call_output'):
        output = kind.endswith('_output')
        body = clean(p.get('output') if output else p.get('arguments',p.get('input','')))
        if len(body)>limit:
            body = body[:limit]+'\n[truncated]'
        return ('output' if output else 'call'), '### '+clean(p.get('name') or kind)+' '+clean(p.get('call_id',''))+'\n\n'+body

def sync(src, root, scope, messages, calls, limit):
    if min(messages,calls,limit)<1:
        raise ValueError('Limits must be positive')
    with src.open('rb') as f:
        head = json.loads(f.readline())
    meta = head['payload'] if head.get('type')=='session_meta' else {}
    sid = str(meta.get('id') or src.stem)
    key = sid if re.fullmatch('[a-zA-Z0-9_-]{1,90}',sid) and clean(sid)==sid else digest(sid.encode())
    note = root/('session-'+key+'.md')
    folder = root/'.session-history'/('session-'+key)
    folder.mkdir(parents=True,exist_ok=True)
    with (folder/'lock').open('a+b') as lock, src.open('rb') as f:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        state = folder/'state.json'
        old = json.loads(state.read_bytes()) if state.exists() else {}
        if note.exists() and digest(note.read_bytes())!=old.get('hash'):
            raise ValueError('Note edited externally; preserve edits before syncing')
        opts = [messages,calls,limit,2]
        offset = old.get('offset',0)
        prefix = hashlib.sha256()
        left = offset
        while left:
            block = f.read(min(left,1048576))
            if not block: break
            prefix.update(block); left-=len(block)
        if old and (left or prefix.hexdigest()!=old['prefix']):
            raise ValueError('Source changed or shortened; saved history preserved')
        if old.get('options')!=opts:
            f.seek(0); prefix=hashlib.sha256(); old={}
        parts = old.get('parts',[]).copy()
        pending = old.get('pending',[])
        recent = old.get('recent',[])
        highlights = old.get('highlights',[])
        counts = old.get('counts',[0,0,0])
        size = os.fstat(f.fileno()).st_size
        def freeze():
            if not pending: return
            blob = ('\n\n'.join(x[1] for x in pending)+'\n').encode()
            part = folder/(digest(blob)+'.txt')
            if not part.exists(): publish(part,blob)
            parts.append(part.name); pending.clear()
        nmsg = sum(x[0]=='message' for x in pending)
        ncall = sum(x[0]=='call' for x in pending)
        while f.tell()<size:
            raw = f.readline(size-f.tell())
            try: record=json.loads(raw) if raw.strip() else {}
            except (ValueError,UnicodeError):
                if not raw.endswith(b'\n'):
                    f.seek(-len(raw),1);print('Incomplete final record deferred',file=sys.stderr);break
                raise ValueError('Invalid JSONL record at byte '+str(f.tell()-len(raw))) from None
            prefix.update(raw)
            if not raw.strip(): continue
            if record.get('type')!='response_item': continue
            item = event(record['payload'],limit)
            if not item: continue
            kind, text = item
            if (kind=='message' and nmsg>=messages) or (kind=='call' and ncall>=calls):
                freeze();nmsg=ncall=0
            pending.append(item)
            nmsg+=kind=='message'; ncall+=kind=='call'
            counts[['message','call','output'].index(kind)]+=1
            if kind=='message':
                recent=(recent+[text])[-messages:]
                if re.search('完成|决定|约定|已验证|decision|verified|completed',text,re.I):
                    highlights=(highlights+[text.split('\n\n',1)[1][:200]])[-10:]
        if not sum(counts): raise ValueError('No exportable events')
        if old and old['counts']==counts and note.exists() and old['offset']==f.tell(): return note
        links = '\n'.join(f'[{i+1}]({(folder/name).relative_to(root).as_posix()})' for i,name in enumerate(parts))
        tools = '\n\n'.join(x[1] for x in pending if x[0]!='message')
        body = '\n\n'.join(['# Codex Session Sync - '+key,'## Metadata',f'- Session ID: {key}\n- Scope: {scope}\n- Started: '+clean(meta.get('timestamp',''))+'\n- CWD: '+clean(meta.get('cwd',''))+'\n- Source JSONL: '+clean(src)+f'\n- Messages / calls / outputs: {counts}', '## Conversation (newest first)',*reversed(recent),'## Completed Nodes / Decisions (excerpts)',*highlights,'## Archive (oldest first)',links,'## Tool And Command Log',tools])+'\n'
        data=body.encode(); checksum=digest(data)
        if checksum!=old.get('hash') or not note.exists():
            if note.exists():
                prior=note.read_bytes(); backup=folder/(digest(prior)+'.snapshot')
                if not backup.exists(): publish(backup,prior)
            publish(note,data)
        publish(state,json.dumps(dict(hash=checksum,options=opts,offset=f.tell(),prefix=prefix.hexdigest(),parts=parts,pending=pending,recent=recent,counts=counts,highlights=highlights),ensure_ascii=False).encode())
        return note

if __name__=='__main__':
    print(sync(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3],*map(int,sys.argv[4:])).name)
