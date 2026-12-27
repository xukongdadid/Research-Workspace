"""Explicit non-AI workflows shared by the Flutter forms and bridge tests."""
from __future__ import annotations
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
import json

from youth_research.application.life_vault_service import LifeVaultLockedError
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.research_paper_service import PAPER_MODULES
from youth_research.application.finance_service import VALID_PLATFORMS
from youth_research.application.finance_workflow import CATEGORY_ACTIONS, extend_finance_definition, finance_snapshot

def field(key, label, kind="text", *, source=None, options=None, required=True, default=None):
    result = dict(key=key, label=label, kind=kind, required=required)
    if source: result["source"] = source
    if options: result["options"] = [dict(value=k, label=v) for k, v in options]
    if default is not None: result["default"] = default
    return result

def choice(key, label, source, required=True):
    return field(key, label, "select", source=source, required=required)

def select(key, label, pairs, **kw):
    return field(key, label, "select", options=pairs, **kw)

def operation(key, label, fields=(), *, confirm=None, edit_source=None, defaults=None):
    result = dict(key=key, label=label, fields=list(fields))
    if confirm: result["confirm"] = confirm
    if edit_source: result["edit_source"] = edit_source
    if defaults: result["defaults"] = defaults
    return result

def table(key, label, columns):
    return dict(key=key, label=label, columns=[dict(key=k, label=v) for k, v in columns])

def section(key, label, description, tables, actions):
    return dict(key=key, label=label, description=description, tables=tables, actions=actions)

TEXT = lambda k,l: field(k,l,required=False)
NOTE = lambda: field("description","备注","textarea",required=False)
DATE = lambda k,l,required=False: field(k,l,"date",required=required)
TIME = lambda k,l,required=False: field(k,l,"datetime",required=required)
MONEY = lambda k,l,required=True: field(k,l,"money",required=required)
BOOL = lambda k,l,default=False: field(k,l,"bool",default=default,required=False)
REASON = field("reason","原因","textarea")
FREQ = select("recurrence_frequency","重复规则",[("", "不重复"),("daily","每天"),("workdays","工作日"),("weekly","每周"),("monthly","每月"),("yearly","每年")],required=False)
ENTITY = choice("entity","关联对象","entities")
SOURCE = field("source_path","本地文件","file")
ACCOUNT_FIELDS = [field("name","账户名称"),
    select("account_type","账户类型", [("bank","银行卡 · 储蓄"),("wallet","平台钱包"),("cash","现金"),("wechat","微信"),("alipay","支付宝"),("credit_card","信用卡"),("huabei","花呗"),("other_credit","其他信用账户")]),
    select("fund_scope","资金归属",[("personal","个人"),("research_group","课题组")],default="personal"),
    MONEY("opening_cents","期初余额（元）",False), MONEY("credit_limit_cents","信用额度（元）",False),
    DATE("due_date","还款日"), TEXT("notes","备注"), BOOL("include_in_available","计入可用资金",True),
    field("platform","主关联平台","select",required=False,options=list(VALID_PLATFORMS.items())),
    TEXT("institution","开户机构"), TEXT("masked_account_no","账户尾号"), TEXT("book_id","经费本子")]
EVENT_FIELDS = [field("title","日程标题"),TIME("start_at","开始时间",True),TIME("end_at","结束时间"),
    TEXT("location","地点"),NOTE(),BOOL("all_day","全天"),FREQ,
    field("reminder_minutes","提前提醒（分钟，逗号分隔）",required=False,default="60,0")]
CAL_DEFAULTS = dict(event_type="general",end_at=None,location=None,description=None,all_day=False)
PERIODS = [("daily","日"),("weekly","周"),("monthly","月")]

CATALOG = [
 section("finance","财务","账户、收支、预算与还款，金额按分精确记录。", [
    table("accounts","账户",[("name","名称"),("balance_cents","余额"),("current_debt_cents","欠款"),("due_date","还款日")]),
    table("transactions","流水",[("account_name","账户"),("transaction_type","类型"),("amount_cents","金额"),("occurred_at","时间"),("description","备注")]),
    table("budgets","预算",[("month_key","月份"),("total_budget_cents","预算"),("spent_cents","已用")]),
    table("savings","储蓄目标",[("name","目标"),("target_cents","目标金额"),("current_cents","已存")])], [
    operation("create_account","新增账户",ACCOUNT_FIELDS),
    operation("update_account","编辑账户",[choice("account_id","账户","accounts"),*ACCOUNT_FIELDS[:1],ACCOUNT_FIELDS[2],*ACCOUNT_FIELDS[4:]],edit_source="accounts"),
    operation("record_income","记收入",[choice("account_id","收款账户","cash"),MONEY("amount_cents","金额（元）"),choice("category_id","分类","income_categories",False),TIME("occurred_at","发生时间"),NOTE()]),
    operation("record_cash_expense","记支出",[choice("account_id","付款账户","cash"),MONEY("amount_cents","金额（元）"),choice("category_id","分类","expense_categories",False),TIME("occurred_at","发生时间"),NOTE()]),
    operation("record_credit_expense","信用消费",[choice("credit_account_id","信用账户","credit"),MONEY("amount_cents","金额（元）"),choice("category_id","分类","expense_categories",False),TIME("occurred_at","发生时间"),NOTE()]),
    operation("record_transfer","账户转账",[choice("from_account_id","转出账户","cash"),choice("to_account_id","转入账户","cash"),MONEY("amount_cents","金额（元）"),NOTE()]),
    operation("record_repayment","信用还款",[choice("cash_account_id","付款账户","cash"),choice("credit_account_id","信用账户","credit"),MONEY("amount_cents","金额（元）"),NOTE()]),
    operation("set_debt_due_date","设置还款日",[choice("credit_account_id","信用账户","credit"),DATE("due_date","还款日",True)]),
    operation("create_or_update_budget","月度预算",[field("month_key","月份（YYYY-MM）"),MONEY("amount_cents","预算（元）"),TEXT("notes","备注")]),
    operation("create_savings_goal","储蓄目标",[field("name","目标名称"),MONEY("target_cents","目标金额（元）"),MONEY("current_cents","已存金额（元）",False),DATE("target_date","目标日期")]),
    operation("adjust_savings_goal","调整储蓄进度",[choice("goal_id","目标","savings"),MONEY("delta_cents","增减金额（元，可负）")]),
    operation("adjust_account_balance","校准账户余额",[choice("account_id","账户","cash"),MONEY("target_balance_cents","实际余额（元）"),REASON],confirm="校准将生成调整流水，保留历史记录。"),
    operation("delete_finance_transaction","撤销流水",[choice("transaction_id","流水","transactions"),REASON],confirm="确认撤销此流水并反向记账？关联账户余额将同步恢复。")]),
 section("calendar","日历事件","独立安排会议与日程，并与计划互相转换。",[
    table("events","日程",[("title","标题"),("start_at","开始"),("end_at","结束"),("location","地点")])],[
    operation("create_calendar_event","新增日程",EVENT_FIELDS),
    operation("update_calendar_event","编辑日程",[choice("event_id","日程","events"),*EVENT_FIELDS],edit_source="events",defaults=CAL_DEFAULTS),
    operation("create_task_from_event","日程转计划",[choice("event_id","日程","events")]),
    operation("task_to_event","计划转日程",[choice("task_id","计划","tasks")]),
    operation("soft_delete_calendar_event","删除日程",[choice("event_id","日程","events"),BOOL("delete_series","删除整个重复系列"),BOOL("delete_linked_task","同时删除关联计划")],confirm="日程将进入回收站。确认删除？")]),
 section("literature","文献库","从本地 PDF 入库，再进入阅读器做批注、笔记和项目关联。",[
    table("literature","文献",[("title","标题"),("authors","作者"),("publication_year","年份"),("read_status","阅读状态")])],[
    operation("import_pdf","导入 PDF",[field("path","PDF 文件","file"),TEXT("title","文献标题（留空使用文件名）"),
       select("storage_mode","存储方式",[("managed_copy","复制到资料库"),("reference","引用原文件")],default="managed_copy"),
       choice("project_id","关联项目","projects",False),
       select("duplicate_action","重复文件处理",[("reuse","复用已有文献"),("reject","拒绝重复导入"),("create","建立新条目")],default="reuse")]),
    operation("create_literature","手工录入",[field("title","标题"),TEXT("authors","作者"),field("publication_year","年份","int",required=False),TEXT("doi","DOI"),TEXT("url","链接")]),
    operation("link_literature_project","关联项目",[choice("literature_id","文献","literature"),choice("project_id","项目","projects")]),
    operation("create_literature_task","创建深读计划",[choice("literature_id","文献","literature")]),
    operation("soft_delete_literature","移至回收站",[choice("literature_id","文献","literature")],confirm="文献记录将进入回收站，原始文件保留。")]),
 section("research","科研关联","把任务、实验、资产和成果连接到具体项目。",[
    table("projects","项目",[("name","名称"),("status","状态"),("objectives","目标")]),
    table("assets","科研资产",[("name","名称"),("asset_type","类型"),("project_name","项目")])],[
    operation("create_experiment","创建实验",[choice("project_id","项目","projects"),field("name","名称"),
        choice("paper_id","论文","papers",False),choice("task_id","计划","tasks",False),
        TEXT("status","状态"),TEXT("result_summary","结果摘要")]),
    operation("link_project_task","关联计划",[choice("project_id","项目","projects"),choice("task_id","计划","tasks")]),
    operation("link_project_paper","关联论文",[choice("project_id","项目","projects"),choice("paper_id","论文","papers")]),
    operation("create_asset_version","保存资产版本",[choice("asset_id","资产","assets"),field("version_label","版本名称"),TEXT("change_notes","变更说明")]),
    operation("add_asset_dependency","关联资产依赖",[choice("source_asset_id","来源资产","assets"),choice("target_asset_id","依赖资产","assets")]),
    operation("record_experiment_reproduction","记录复现",[choice("experiment_id","实验","experiments"),BOOL("success","复现成功"),field("result_summary","结果摘要","textarea"),TEXT("differences","差异")])]),
 section("papers","论文流程","维护投稿轮次、关键节点和写作模块。",[
    table("papers","论文",[("title","标题"),("status","状态"),("target_journal","期刊")]),
    table("deadlines","截止节点",[("title","节点"),("due_at","截止时间"),("is_completed","已完成")]),
    table("rounds","投稿轮次",[("journal_name","期刊"),("round_number","轮次"),("decision","决定")])],[
    operation("add_paper_deadline","新增论文节点",[choice("paper_id","论文","papers"),field("title","节点名称"),
      select("deadline_type","节点类型",[("submission","投稿"),("revision","返修"),("other","其他")]),TIME("due_at","截止时间",True),BOOL("create_task_and_event","同时创建计划和日程",True)]),
    operation("complete_paper_deadline","完成论文节点",[choice("deadline_id","节点","deadlines")]),
    operation("record_submission_round","记录投稿轮次",[choice("paper_id","论文","papers"),field("round_number","轮次","int"),field("journal_name","期刊"),
      TIME("submitted_at","投稿时间"),TEXT("decision","编辑决定"),TIME("response_deadline","回复截止时间")]),
    operation("update_paper_module","更新写作模块",[choice("paper_id","论文","papers"),
      select("module_type","模块",PAPER_MODULES),
      select("status","状态",[("not_started","未开始"),("in_progress","进行中"),("completed","已完成")]),TEXT("notes","备注")]),
    operation("link_paper_task","关联计划",[choice("paper_id","论文","papers"),choice("task_id","计划","tasks")]),
    operation("link_paper_advisor","关联导师事项",[choice("paper_id","论文","papers"),choice("advisor_item_id","导师事项","advisor")])]),
 section("advisor","导师闭环","将要求转为可执行计划，并保留项目与论文关联。",[
    table("advisor","导师事项",[("title","事项"),("advisor_name","导师"),("status","状态"),("reply_status","回复状态")])],[
    operation("advisor_to_task","一键转计划",[choice("advisor_item_id","导师事项","advisor"),TIME("due_at","截止时间"),BOOL("create_calendar_event","同时创建日程",True)]),
    operation("link_advisor_project","关联项目",[choice("item_id","导师事项","advisor"),choice("project_id","项目","projects")]),
    operation("link_advisor_paper","关联论文",[choice("item_id","导师事项","advisor"),choice("paper_id","论文","papers")])]),
 section("growth","日周月复盘","保存结构化复盘、编辑历史记录，并汇总周期指标。",[
    table("reviews","复盘记录",[("period_type","周期"),("period_start","开始日期"),("period_end","结束日期"),("status","状态")]),
    table("templates","复盘模板",[("name","模板"),("period_type","周期")])],[
    operation("structured_review","填写复盘",[select("period_type","周期",PERIODS),DATE("period_start","开始日期",True),DATE("period_end","结束日期",True),
      choice("template_id","模板（可选）","templates",False),field("template_answers","模板问题","answers",required=False),field("achievements","进展与收获","textarea",required=False),
      field("problems","问题与原因","textarea",required=False),field("next_actions","下一步行动","textarea",required=False),BOOL("complete","标记完成")]),
    operation("edit_structured_review","编辑历史复盘",[choice("review_id","复盘","reviews"),choice("template_id","模板（可选）","templates",False),field("template_answers","模板问题","answers",required=False),field("achievements","进展与收获","textarea",required=False),
      field("problems","问题与原因","textarea",required=False),field("next_actions","下一步行动","textarea",required=False),BOOL("complete","标记完成")],edit_source="reviews"),
    operation("create_review_template","新增复盘模板",[field("name","模板名称"),select("period_type","周期",PERIODS),
      field("prompts","问题（每行一项）","textarea")])]),
 section("tasks","计划规则与周期","管理依赖、周期例外和任务模板。",[
    table("tasks","计划",[("title","标题"),("due_at","截止"),("status_name","状态")]),
    ],[
    operation("reopen_task","撤销完成",[choice("task_id","已完成计划","completed_tasks"),REASON],confirm="任务将重新打开，相关完成奖励会冲正。"),
    operation("add_task_dependency","添加依赖",[choice("predecessor_task_id","前置计划","tasks"),choice("successor_task_id","后续计划","tasks")]),
    operation("force_start_task","强制开始",[choice("task_id","计划","open_tasks"),REASON]),
    operation("handle_missed_recurring_task","周期漏做处理",[choice("task_id","周期计划","recurring_tasks"),
      select("action","处理方式",[("skip","跳过本次"),("postpone","顺延"),("make_up","补做")]),REASON]),
    operation("save_task_as_template","保存任务模板",[choice("task_id","计划","tasks"),field("name","模板名称")]),
    operation("generate_task_template","从模板生成",[choice("template_id","模板","task_templates")])]),
 section("data","数据管理","标签、附件、回收站、导出与完整备份恢复。",[
    table("attachments","附件",[("display_name","名称"),("original_name","文件名"),("category","分类"),("status","状态")]),
    table("tags","标签",[("name","名称"),("group_name","分组")]),
    table("recycle","回收站",[("display_name","名称"),("entity_type","类型"),("deleted_at","删除时间")]),
    table("backups","备份",[("backup_type","类型"),("created_at","时间"),("status","状态"),("backup_path","位置")]),
    table("logs","操作历史",[("operation_type","操作"),("entity_type","对象类型"),("occurred_at","时间")])],[
    operation("create_tag","新增标签",[field("name","标签名称"),choice("group_id","标签分组","tag_groups",False)]),
    operation("create_tag_group","新增标签分组",[field("name","分组名称")]),
    operation("set_entity_tags","设置对象标签",[ENTITY,field("tag_ids","标签","multi",source="tags",required=False)]),
    operation("add_entity_attachment","关联附件",[ENTITY,SOURCE,BOOL("managed_copy","复制到附件库",True)]),
    operation("add_attachment","导入附件",[SOURCE,BOOL("managed_copy","复制到附件库",True),TEXT("category","分类")]),
    operation("verify_attachment","检查附件",[choice("attachment_id","附件","attachments")]),
    operation("open_attachment","打开附件",[choice("attachment_id","附件","attachments")]),
    operation("restore_deleted_item","恢复回收记录",[choice("item_key","回收记录","recycle")]),
    operation("permanently_delete_item","永久删除",[choice("item_key","回收记录","recycle"),field("confirm_text","输入“永久删除”")],confirm="永久删除无法撤销，请确认已经备份。"),
    operation("undo_last_operation","撤销最近可撤销操作",confirm="撤销最近一项支持撤销的操作？"),
    operation("create_backup","创建完整备份"),
    operation("validate_backup","校验备份",[field("backup_path","备份 ZIP","file")]),
    operation("restore_backup","恢复完整备份",[field("backup_path","备份 ZIP","file")],confirm="当前数据将恢复到所选备份；恢复前自动备份当前状态。请先关闭其他科研工作站窗口。"),
    operation("export_module","导出数据",[select("module","模块",[(x,y) for x,y in [("tasks","计划"),("calendar","日历"),("research","项目"),("literature","文献"),("papers","论文"),("advisor","导师"),("finance","财务"),("review","复盘")]]),
      field("output_path","保存为 CSV 或 XLSX","save_file")])]),
 section("notifications","提醒服务","检查后台运行与真实 Windows 通知，管理开机启动。",[
    table("notification_status","服务状态",[("status","运行状态"),("last_heartbeat_at","最近心跳"),("last_error","最近错误")])],[
    operation("start_reminders","启动后台提醒"),
    operation("notification_test","发送测试通知"),
    operation("configure_startup","开机启动",[BOOL("enabled","开机启动后台提醒",True)]),
    operation("notification_preference","提醒开关",[BOOL("enabled","启用提醒",True)])]),
]

extend_finance_definition(CATALOG[0], field=field, choice=choice, operation=operation)

DIRECT = {
 a["key"] for s in CATALOG for a in s["actions"]
} - {"import_pdf","create_literature","structured_review","edit_structured_review","create_review_template",
     "record_submission_round","advisor_to_task","reopen_task","task_to_event","open_attachment",
     "configure_startup","start_reminders","notification_test","notification_preference","restore_backup"}
OPERATIONS = {a["key"]: a for s in CATALOG for a in s["actions"]}

AUTHENTICATED_SYSTEM_ACTIONS = {
    "start_reminders", "configure_startup", "notification_test", "notification_preference",
}


class WorkflowService:
    def __init__(self, service: WorkbenchUiService):
        self.service = service

    def snapshot(self, section_key: str) -> dict:
        if self.service.life_vault.status()["locked"]:
            return self._snapshot(section_key, locked=True)
        try:
            result = self._snapshot(section_key, locked=False)
        except LifeVaultLockedError:
            return self._snapshot(section_key, locked=True)
        if self.service.life_vault.status()["locked"]:
            return self._snapshot(section_key, locked=True)
        return result

    def _snapshot(self, section_key: str, *, locked=None) -> dict:
        s = self.service
        definition = next((item for item in CATALOG if item["key"] == section_key), None)
        if definition is None: raise ValidationError("工作台不存在")
        if locked is None:
            locked = s.life_vault.status()["locked"]
        if section_key == "finance" and not locked:
            return finance_snapshot(s, definition, [dict(key=item["key"], label=item["label"]) for item in CATALOG])
        # Shared choices make relations selectable by title, never by a typed UUID.
        tasks = s.list_tasks()
        projects = s._visible_rows("research_project", s.list_projects())
        papers = s._visible_rows("paper", s.list_papers())
        advisor = s._visible_rows("advisor_item", s.list_advisor_items())
        literature = s._visible_rows("literature_item", s.list_literature())
        accounts = [] if locked else s.list_accounts()
        reviews = [] if locked else s.list_reviews(limit=1000)
        for row in reviews:
            answers = json.loads(row.get("answers_json") or "{}")
            row.update({key: answers.get(key, "") for key in ("achievements","problems","next_actions")})
            row["template_answers"] = {k:v for k,v in answers.items() if k not in ("achievements","problems","next_actions")}
            row["name"] = f"{row['period_start']} — {row['period_end']}"
            row["complete"] = row.get("status") == "completed"
        categories = [] if locked else s.list_transaction_categories()
        data = dict(tasks=tasks,projects=projects,papers=papers,advisor=advisor,literature=literature,
                    accounts=accounts, reviews=reviews, templates=[] if locked else s.list_review_templates(),
                    cash=[a for a in accounts if not a["is_credit_account"] and a["status"] != "disabled"],
                    credit=[a for a in accounts if a["is_credit_account"] and a["status"] != "disabled"],
                    open_tasks=[t for t in tasks if t["status_code"] not in ("completed","failed")],
                    completed_tasks=[t for t in tasks if t["status_code"] == "completed"],
                    recurring_tasks=[t for t in tasks if t.get("recurrence_rule_id")],
                    income_categories=[c for c in categories if c["transaction_type"] == "income"],
                    expense_categories=[c for c in categories if c["transaction_type"] in ("expense","cash_expense","credit_expense")])
        loaders = dict(transactions=s.list_transactions,budgets=s.list_budgets,savings=s.list_savings_goals,
                       events=s.list_calendar_events,assets=s.list_research_assets,points=s.list_point_transactions,
                       bets=s.list_point_bets,task_templates=s.list_task_templates,tags=s.list_tags,tag_groups=s.list_tag_groups,
                       attachments=s.list_attachments,recycle=s.list_deleted_items,backups=s.list_backups,logs=s.list_operation_logs,
                       notification_status=lambda: [s.service_status()] if s.service_status() else [],
                       deadlines=lambda: [d for p in papers for d in s.list_paper_deadlines(p["id"])],
                       rounds=lambda: [d for p in papers for d in s.list_paper_submission_rounds(p["id"])],
                       experiments=lambda: [d for p in projects for d in s.list_project_experiments(p["id"])])
        needed = {t["key"] for t in definition["tables"]} | {f.get("source") for a in definition["actions"] for f in a["fields"]}
        for key in needed:
            if key in loaders:
                data[key] = [] if locked and key in {"transactions", "budgets", "savings", "points", "bets"} else loaders[key]()
        if section_key == "growth":
            data["templates"] = [s.review_template(t["id"]) for t in data["templates"]]
        entities = []
        for kind, rows in [("task",tasks),("research_project",projects),("paper",papers),("advisor_item",advisor),
                           ("literature_item",literature),("review_record",reviews)]:
            for row in rows:
                entities.append(dict(id=kind + ":" + row["id"], name=row.get("title") or row.get("name") or row["id"]))
        data["entities"] = entities
        for row in data.get("recycle", []): row["id"] = row["item_key"]
        for row in data.get("transactions", []): row["name"] = f"{row.get('account_name')} · {row.get('amount_cents',0)/100:.2f} · {row.get('description') or row.get('transaction_type')}"
        summary = asdict(s.finance.summary(user_id=s.user_id,month_key=date.today().strftime("%Y-%m"))) if section_key=="finance" and not locked else {}
        return dict(definition=definition, data=data, summary=summary,
                    sections=[dict(key=item["key"],label=item["label"]) for item in CATALOG])

    def execute(self, action: str, raw: dict[str, Any], confirmed=False):
        s = self.service
        if not isinstance(action, str) or not isinstance(raw, dict):
            raise ValidationError("操作参数格式无效")
        if action in AUTHENTICATED_SYSTEM_ACTIONS | {"validate_backup", "restore_backup", "create_backup"}:
            from .auth_security_service import AuthorizationError
            from .security_bridge import SecurityBridge

            manager = s.connection_manager
            if s.life_vault.authenticated_archive or SecurityBridge(manager, manager.path_string).authenticated_mode():
                raise AuthorizationError()
        if (any(section["key"] in {"finance", "growth"} and
                any(item["key"] == action for item in section["actions"])
                for section in CATALOG)
                or action == "export_module" and raw.get("module") in {"finance", "review"}):
            s.life_vault.require_unlocked()
        spec = OPERATIONS.get(action)
        if spec is None: raise ValidationError("操作不存在")
        if spec.get("confirm") and not confirmed: raise ValidationError("此操作需要确认")
        allowed = {f["key"] for f in spec["fields"]}
        if set(raw) - allowed: raise ValidationError("操作包含未知字段")
        values = dict(spec.get("defaults") or {})
        for f in spec["fields"]:
            key = f["key"]
            value = raw.get(key, f.get("default"))
            if value is None or value == "":
                if f["required"]: raise ValidationError(f"{f['label']}不能为空")
                continue
            if f["kind"] == "money":
                try:
                    amount = Decimal(str(value)) * 100
                    if not amount.is_finite() or amount != amount.to_integral_value():
                        raise ValueError()
                    value = int(amount)
                except (InvalidOperation, ValueError):
                    raise ValidationError(f"{f['label']}必须是最多两位小数的金额")
            elif f["kind"] == "int":
                try:
                    parsed = int(value)
                    if isinstance(value, bool) or str(parsed) != str(value):
                        raise ValueError()
                except (TypeError, ValueError, OverflowError):
                    raise ValidationError(f"{f['label']}必须为整数") from None
                value = parsed
            elif f["kind"] == "bool":
                if not isinstance(value,bool): raise ValidationError(f"{f['label']}必须是开关值")
            elif f["kind"] in ("date","datetime"):
                try:
                    parsed = date.fromisoformat(value) if f["kind"]=="date" else datetime.fromisoformat(value.replace("Z","+00:00"))
                    if f["kind"]=="datetime" and parsed.tzinfo is None: raise ValueError()
                except (AttributeError, TypeError, ValueError): raise ValidationError(f"{f['label']}格式无效") from None
            if f.get("options") and value not in [o["value"] for o in f["options"]]: raise ValidationError("选项无效")
            values[key] = value
        from .resource_ownership import (
            IMPORT_PATH_FIELDS, OWNED_FIELDS, authenticated_import_mode, require_owned, validate_import_paths,
        )
        from .security_bridge import SecurityBridge

        if values.keys() & OWNED_FIELDS.keys() and (
            s.life_vault.authenticated_archive
            or SecurityBridge(s.connection_manager, s.connection_manager.path_string).authenticated_mode()
        ):
            with s.connection_manager.read_connection() as conn:
                for key in values.keys() & OWNED_FIELDS.keys():
                    kind = OWNED_FIELDS[key]
                    if key == "goal_id" and "growth" in action:
                        kind = "growth_goal"
                    if key == "template_id" and action != "generate_task_template":
                        kind = "review_template"
                    require_owned(conn, s.user_id, kind, values[key], vault=s.life_vault)
        if import_field := IMPORT_PATH_FIELDS.get(action):
            with s.connection_manager.read_connection() as conn:
                validate_import_paths(
                    conn, s.connection_manager, s.user_id, values, import_field,
                    authenticated=authenticated_import_mode(conn, s.life_vault), vault=s.life_vault,
                    allow_owned_managed_attachment=action in {"add_attachment", "add_entity_attachment"},
                )
        if "reminder_minutes" in values:
            try: values["reminder_offsets"] = [int(v.strip()) for v in values.pop("reminder_minutes").split(",") if v.strip()]
            except (AttributeError, ValueError): raise ValidationError("提醒提前量必须为整数分钟") from None
        if action=="update_calendar_event": values.setdefault("reminder_offsets", [])
        if "entity" in values:
            entity = values.pop("entity")
            kind, separator, identity = entity.partition(":") if isinstance(entity, str) else ("", "", "")
            if not separator or not kind or not identity:
                raise ValidationError("关联对象格式无效")
            values.update(entity_type=kind, entity_id=identity)
        if action=="set_entity_tags": values.setdefault("tag_ids", [])
        for key in ("source_path","backup_path","output_path"):
            if key in values and action in ("add_attachment","validate_backup","restore_backup","export_module"):
                values[key] = Path(values[key]).expanduser()
        if action=="import_pdf":
            project = values.pop("project_id",None)
            if project is not None:
                s._guard_private_write("research_project", project)
            title = values.pop("title",None)
            return s.research_workspace.import_pdf(user_id=s.user_id, metadata={"title":title} if title else None,
                                                   project_ids=[project] if project else [], **values)
        if action=="create_literature":
            return s.create_literature(dict(read_status="queued",priority="medium",**values))
        if action=="record_submission_round": return s.record_submission_round(**values)
        if action=="advisor_to_task": return s.advisor.create_task_from_advisor_item(user_id=s.user_id,**values)
        if action=="task_to_event":
            s._guard_private_write("task", values["task_id"])
            task = s.require_task(values["task_id"])
            if not task.get("due_at"): raise ValidationError("请先设置计划截止时间")
            return s.tasks.ensure_task_calendar_event(user_id=s.user_id, task_id=task['id'])
        if action in ("structured_review","edit_structured_review"):
            if action=="edit_structured_review":
                review_id = values.pop("review_id")
                record = next((r for r in s.list_reviews(limit=10000) if r["id"]==review_id),None)
                if record is None: raise ValidationError("复盘不存在")
                values.update({k:record[k] for k in ("period_type","period_start","period_end")})
                if record.get("template_id"): values.setdefault("template_id", record["template_id"])
                previous = json.loads(record.get("answers_json") or "{}")
                values.setdefault("template_answers", {k:v for k,v in previous.items() if k not in ("achievements","problems","next_actions")})
            if values["period_start"] > values["period_end"]: raise ValidationError("结束日期不能早于开始日期")
            answers = {k:values.pop(k,"") for k in ("achievements","problems","next_actions")}
            extra = values.pop("template_answers", {})
            if not isinstance(extra, dict): raise ValidationError("模板答案格式无效")
            if values.get("template_id"):
                template = s.review_template(values["template_id"])
                if template["period_type"] != values["period_type"]: raise ValidationError("模板与复盘周期不匹配")
                for question in template["fields"]:
                    answer = extra.get(question["field_key"], "")
                    if values.get("complete") and question["is_required"] and not str(answer).strip():
                        raise ValidationError(f"请填写：{question['prompt']}")
                    answers[question["field_key"]] = answer
            return s.save_structured_review(answers=answers, selected_metric_keys=list(s.period_metrics(values["period_start"], values["period_end"])), **values)
        if action=="create_review_template":
            prompts = values.pop("prompts").splitlines()
            fields=[dict(field_key=f"question_{i}",prompt=p.strip(),field_type="long_text",is_required=False,sort_order=i)
                    for i,p in enumerate(prompts) if p.strip()]
            return s.save_review_template(fields=fields,**values)
        if action=="reopen_task":
            from youth_research.application.task_completion_reversal_service import TaskCompletionReversalService
            task = s.require_task(values["task_id"])
            review_date = datetime.fromisoformat(task["completed_at"].replace("Z","+00:00")).astimezone().date().isoformat()
            review = s.reviews.ensure_daily_review(s.user_id, review_date)
            return TaskCompletionReversalService(s.life_connection_manager).reopen_completed_task_with_points(user_id=s.user_id,review_id=review,**values)
        if action=="open_attachment":
            import os
            preview = s.open_attachment(values["attachment_id"])
            path = preview.get("path")
            if path is None:
                return dict(opened=True, **preview)
            if not Path(path).is_file(): raise ValidationError("附件文件不存在")
            os.startfile(path)
            return dict(opened=True)
        if action in ("start_reminders","configure_startup","notification_preference","notification_test"):
            from youth_research.reminder_service.runtime import start_reminder_worker, configure_startup
            if action=="notification_test":
                from youth_research.reminder_service.windows_sender import WindowsNotificationSender
                from youth_research.reminder_service.service import NotificationMessage
                WindowsNotificationSender().send(NotificationMessage("科研工作站提醒测试","这是一条本地测试通知。","manual-test"))
                return dict(message="Windows 已接受测试通知；请检查通知中心。")
            if action=="configure_startup":
                configure_startup(s.paths.database_path, values["enabled"])
                s.set_setting("notifications.startup_enabled",values["enabled"])
                return dict(saved=True)
            if action=="notification_preference":
                s.set_setting("notifications.enabled",values["enabled"])
            return dict(process_id=start_reminder_worker(s.paths.database_path))
        if action=="restore_backup":
            from youth_research.reminder_service.runtime import stop_reminder_worker, start_reminder_worker, worker_is_running
            running = worker_is_running(s.paths.database_path)
            stop_reminder_worker(s.paths.database_path)
            try:
                return s.restore_backup(values["backup_path"])
            finally:
                if running: start_reminder_worker(s.paths.database_path)
        if action in CATEGORY_ACTIONS:
            return getattr(s.finance, action)(user_id=s.user_id, **values)
        if action in DIRECT:
            return getattr(s,action)(**values)
        raise ValidationError("未实现的操作")
