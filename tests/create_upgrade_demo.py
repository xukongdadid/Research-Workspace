"""Create a disposable archive for Windows acceptance; never opens the formal archive."""
import json
import os
import tempfile
from pathlib import Path

os.environ['YOUTH_RESEARCH_RUN_MODE']='test'
root=Path(tempfile.mkdtemp(prefix='dws-upgrade-acceptance-'))
os.environ['YOUTH_RESEARCH_DATA_DIR']=str(root)

from youth_research.bootstrap import bootstrap_app
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.application.personal_finance import PersonalFinance
from youth_research.application.personal_reader import PersonalReader
from youth_research.application.personal_research import PersonalResearch
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject

service=WorkbenchUiService.from_context(bootstrap_app(root))
finance=PersonalFinance(service);reader=PersonalReader(service);research=PersonalResearch(service)
project=service.create_project(name='非 AI 升级验收项目',scientific_questions='如何把图表追溯到数据、代码和配置？')
account=service.finance.create_account(user_id=service.user_id,name='日常账户',account_type='cash',opening_balance_cents=500000)
with service.connection_manager.transaction() as conn:
    category=conn.execute("SELECT id FROM transaction_categories WHERE user_id=? AND name='餐饮'",(service.user_id,)).fetchone()[0]
for index in range(45):
    finance.record(account_id=account,amount_cents=1234+index,occurred_at=f'2026-09-{1+index%12:02d}T12:{index:02d}:00+08:00',category_id=category,description=f'验收消费 {index+1}')
service.finance.create_or_update_budget(user_id=service.user_id,month_key='2026-09',total_budget_cents=100000)
finance.budget(month_key='2026-09',category_id=category,amount_cents=50000)
finance.schedule(name='每月订阅',payload=dict(account_id=account,amount_cents=2000,transaction_type='expense'),frequency='monthly',next_date='2026-09-01')
assets=[]
for index in range(2):
    path=root/'source'/str(index)/'same.csv';path.parent.mkdir(parents=True);path.write_text(f'x,y\n{index},{index+1}')
    assets.append(service.research.add_asset(legacy_compat=True, user_id=service.user_id,project_id=project,name=f'同名数据 {index+1}',asset_type='data',source_path=path,storage_mode='managed_copy'))
papers=[]
for index,title in enumerate(['Evidence and reproducibility','From data to figures']):
    writer=PdfWriter();page=writer.add_blank_page(width=600,height=800)
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
    page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
    content=DecodedStreamObject();content.set_data(f'BT /F1 24 Tf 45 740 Td ({title}) Tj 0 -55 Td /F1 14 Tf (Raw data -> code and config -> experiment -> figure.) Tj 0 -35 Td (Persistent reading notes preserve the source and page.) Tj ET'.encode())
    page[NameObject('/Contents')]=writer._add_object(content)
    path=root/f'paper-{index}.pdf'
    with path.open('wb') as stream:writer.write(stream)
    imported=service.research_workspace.import_pdf(user_id=service.user_id,path=path,storage_mode='managed_copy',project_ids=[project],metadata={'title':title})
    papers.append(imported['literature_id']);reader.index_pdf(literature_id=imported['literature_id'])
report={'root':str(root),'project_id':project,'account_id':account,'assets':assets,'literature_ids':papers}
(root/'acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(report,ensure_ascii=False))
