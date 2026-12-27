"""Exercise the shipped JSON bridge against an explicitly supplied acceptance archive."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

executable=Path(sys.argv[1]).resolve()
fixture=json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))
root=Path(fixture['root']).resolve()
assert root.name.startswith('dws-upgrade-acceptance-'), 'Only disposable acceptance archives are allowed'
env=dict(os.environ,YOUTH_RESEARCH_DATA_DIR=str(root),YOUTH_RESEARCH_RUN_MODE='test')
errors=(root/'packaged-stderr.txt').open('w',encoding='utf-8')
process=subprocess.Popen([str(executable)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=errors,text=True,encoding='utf-8',env=env,cwd=root)
request_id=0
token=None
checks=[]
def call(method,**params):
    global request_id,token
    request_id+=1
    if token:params['_archive_token']=token
    process.stdin.write(json.dumps(dict(id=request_id,method=method,params=params),ensure_ascii=False)+'\n');process.stdin.flush()
    response=json.loads(process.stdout.readline())
    assert response['ok'],response
    return response['result']
def check(label,condition):
    assert condition,label
    checks.append(label)
def job(kind,params):
    identity='acceptance-'+str(uuid4())
    first=call('workbench/jobs/start',kind=kind,params=params,operation_id=identity)
    second=call('workbench/jobs/start',kind=kind,params=params,operation_id=identity)
    assert first['job_id']==second['job_id']
    deadline=time.monotonic()+45
    while time.monotonic()<deadline:
        state=call('workbench/jobs/list',job_id=first['job_id'])['items'][0]
        if state['status']=='completed':return json.loads(state['result_json'])
        assert state['status'] not in {'failed','cancelled'},state
        time.sleep(.1)
    raise AssertionError('Job timed out')
try:
    session=call('session/current');token=session['session_token']
    check('isolated archive',Path(session['storage']['data_dir']).resolve()==root)
    first=call('workbench/finance/ledger',month_key='2026-09',limit=20)
    second=call('workbench/finance/ledger',month_key='2026-09',limit=20,offset=20)
    check('paged ledger and independent totals',first['summary']==second['summary'] and len(first['items'])==20)
    check('finance tools',bool(call('workbench/finance/overview')))
    assets=call('workbench/assets/list',project_id=fixture['project_id'])
    check('asset list',assets['total']==2)
    detail=call('workbench/assets/detail',asset_id=fixture['assets'][0])
    check('recoverable immutable snapshot',detail['versions'][0]['recoverable'])
    check('asset content preview',call('workbench/assets/preview',asset_id=fixture['assets'][0])['kind']=='text')
    version=job('assets/version',dict(asset_id=fixture['assets'][0],version_label='packaged-'+str(uuid4())[:8],change_notes='独立包验收'))
    check('snapshot background job',bool(version['version_id']))
    library=call('workbench/reader/library')
    check('library pagination',library['total']==2)
    literature=fixture['literature_ids'][0]
    check('direct document lookup',call('workbench/reader/get',literature_id=literature)['item']['id']==literature)
    check('packaged PDF index',job('reader/index',dict(literature_id=literature))['status']=='indexed')
    check('cross-paper fulltext',call('workbench/reader/search',query='Persistent')['total']==2)
    call('workbench/reader/draft',literature_id=literature,payload={'text':'打包验收中文草稿'})
    check('Chinese draft roundtrip','中文' in json.dumps(call('workbench/reader/draft',literature_id=literature),ensure_ascii=False))
    check('BibTeX dependency',Path(call('workbench/reader/bibliography',format='bibtex',literature_ids=[literature])['path']).is_file())
    check('RIS dependency',Path(call('workbench/reader/bibliography',format='ris',literature_ids=[literature])['path']).is_file())
    check('material export job',Path(job('research/export_package',dict(project_id=fixture['project_id']))['path']).is_file())
    backup=job('backup/create',{})
    check('backup restoration drill',job('backup/drill',dict(path=backup['path']))['valid'])
    report={'executable':str(executable),'archive':str(root),'passed':len(checks),'checks':checks}
    (root/'packaged-results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
finally:
    process.stdin.close()
    try:process.wait(timeout=10)
    except subprocess.TimeoutExpired:process.terminate();process.wait(timeout=10)
    errors.close()
