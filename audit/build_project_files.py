#!/usr/bin/env python3
import os, csv, hashlib, collections, json
from datetime import datetime, timezone
from pathlib import Path
ROOT=Path('/home/user/Doubao/chats/38461728159424770')
AUD=ROOT/'audit'
def top_rel(p):
    return p.relative_to(ROOT).as_posix()
def role_for(rel, ext):
    parts=rel.split('/')
    if '__pycache__' in parts or ext=='.pyc': return 'cache'
    if rel.endswith('.zip') or rel.endswith('.zip.sha256'): return 'archive'
    if parts[-1].startswith('MANIFEST') or rel.endswith('SHA256SUMS.txt'): return 'manifest'
    if ext=='.md' or ext=='.pdf': return 'documentation'
    if ext=='.py': return 'source_code'
    if 'state' in parts or rel.startswith('phase4/common/state'): return 'state'
    if 'logs' in parts or ext=='.log' or 'stdout.log' in rel: return 'log'
    if ext in ('.txt',) and ('dice' in rel or 'decimal' in rel or 'anniversary' in rel or 'take_520' in rel or rel.endswith('dice_output.txt') or 'control_urandom' in rel): return 'digits'
    if '/raw/' in rel or rel.startswith('data_raw/') or '/data/downloads/' in rel or '/historical/' in rel or '/baseline/' in rel:
        return 'raw_or_input_data'
    if ext in ('.csv','.tsv'): return 'table_data'
    if ext in ('.json','.jsonl'): return 'json_report_or_state'
    if ext in ('.html','.htm'): return 'source_page_or_evidence'
    if ext in ('.png','.jpg','.jpeg','.svg'): return 'figure'
    return 'other'
def project_for(rel):
    return rel.split('/')[0] if '/' in rel else 'root'
rows=[]; hashes=collections.defaultdict(list)
for dp,dns,fns in os.walk(ROOT):
    rel_dir=os.path.relpath(dp,ROOT).replace('\\','/')
    # exclude audit outputs and harness temp cache
    if rel_dir=='audit' or rel_dir.startswith('audit/') or rel_dir.startswith('.tmp-tool-results'): continue
    for fn in fns:
        p=Path(dp)/fn
        if not p.is_file(): continue
        rel=top_rel(p); ext=p.suffix.lower()
        h=hashlib.sha256(p.read_bytes()).hexdigest()
        rows.append({'path':rel,'top_project':project_for(rel),'role':role_for(rel,ext),'ext':ext or '(none)',
                     'size_bytes':p.stat().st_size,'mtime_utc':datetime.fromtimestamp(p.stat().st_mtime,timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                     'sha256':h})
        hashes[h].append(rel)
rows.sort(key=lambda r:r['path'])
dup_groups=[]
for h,ps in hashes.items():
    if len(ps)>1: dup_groups.append((h,ps))
dup_groups.sort(key=lambda x:(-len(x[1]),x[1][0]))
dupmap={h:f'DUP_{i+1:03d}' for i,(h,ps) in enumerate(dup_groups)}
for r in rows:
    r['duplicate_group']=dupmap.get(r['sha256'],'')
    rel=r['path']; parts=rel.split('/')
    if r['role']=='cache': status='cache/ignored'
    elif rel.endswith('.zip') or rel.endswith('.zip.sha256'): status='archive'
    elif r['top_project'] in ('multi_source_random','phase3'): status='historical_snapshot_superseded_by_phase4'
    elif r['top_project']=='phase4': status='current_phase4'
    elif r['top_project']=='pulsar_entropy' or r['top_project'] in ('data_raw',): status='current_research_asset'
    elif r['top_project'] in ('icecube_random','icecube_background_sources'): status='current_research_asset_static'
    elif r['top_project']=='reports': status='new_audit_report' if rel!='reports/项目资产总览.md' else 'new_audit_report'
    else: status='historical_root_experiment'
    r['active_status']=status
cols=['path','top_project','role','ext','size_bytes','mtime_utc','sha256','duplicate_group','active_status']
with (AUD/'project_files.csv').open('w',newline='',encoding='utf-8-sig') as f:
    w=csv.DictWriter(f,fieldnames=cols); w.writeheader(); w.writerows(rows)
summary={
 'root':str(ROOT),'generated_utc':datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
 'scope':'all pre-existing project files under root, excluding audit/ deliverables and .tmp-tool-results; includes __pycache__/.pyc marked cache',
 'file_count':len(rows),'total_bytes':sum(r['size_bytes'] for r in rows),
 'by_top_project':{},'by_role':{},'duplicate_groups':len(dup_groups),'duplicate_files':sum(len(x[1]) for x in dup_groups),
 'significant_duplicate_notes':[
  'NMDB Original and Revised Original 24h/7d CSVs are byte-identical within station/window (expected comparator duplicate, not independent data).',
  'multi_source_random and phase3 share identical archived GOES/NMDB raw snapshots and some deterministic outputs.',
  'icecube_random/output copies of hitspool HTML/publicdata pages duplicate icecube_background_sources/raw evidence.',
  'phase3 and phase4 share analysis.py; phase3/phase4 raw GOES/NMDB window differs (different download time), so not identical.'
 ]}
for r in rows:
    t=r['top_project']; summary['by_top_project'].setdefault(t,{'files':0,'bytes':0}); summary['by_top_project'][t]['files']+=1; summary['by_top_project'][t]['bytes']+=r['size_bytes']
    summary['by_role'].setdefault(r['role'],0); summary['by_role'][r['role']]+=1
(AUD/'project_files_summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
print('wrote',len(rows),'rows; dup groups',len(dup_groups))
print(json.dumps(summary['by_top_project'],ensure_ascii=False,indent=2))
