"""Install editable draft Skills and actual repository documentation, idempotently."""

from pathlib import Path
from uuid import uuid5, NAMESPACE_URL
from sqlalchemy import select
from app.db.session import SessionLocal
from app.models.engineering import EngineeringDocument, EngineeringSkill
from app.services import engineering as service
from app.schemas.engineering import SkillInput, DocumentInput

CATALOG = [
    {
        "slug": "project-digest",
        "name": "项目进展简报",
        "description": "从真实任务、职责和群讨论生成有来源的项目进展简报，标明阻塞与下一步。",
        "prompt": "生成供项目负责人阅读的简报。每项明确写任务表记录、群成员陈述或历史文档记载，不能将其提升为现场验证结论。职责分配不等于接单；表格待开始不等于代码未开发。展示姓名和任务名称，内部标识仅放引用。下一步仅提出核实与协调建议，不能代替负责人宣布完成。",
        "sections": ["实际进展", "阻塞与风险", "责任分工", "下一步行动"],
    },
    {
        "slug": "test-plan",
        "name": "测试方案生成",
        "description": "为飞书私聊问答排列六项验收重点，按受控工程规则生成待执行步骤与证据要求。",
        "prompt": "针对飞书私聊问答，读取项目事实和知识后，为授权问答、连续追问、未授权拒绝、去重、Worker恢复、上下文隔离六项检查排序并选择依据。提交结构化检查项，不自行生成实现字段或测试结果。关键步骤由程序契约生成，每项均为待执行。",
        "sections": ["范围与依据", "正常流程用例", "异常与对抗用例", "验收与证据清单"],
    },
    {
        "slug": "release-readiness",
        "name": "发布就绪检查",
        "description": "根据项目现状、测试记录与部署文档，检查版本是否具备发布条件并给出缺失证据。",
        "prompt": "根据项目背景对发布范围、当前版本测试、迁移兼容性、备份、权限配置、回退准备六项核查排序，选择真实来源。提交结构化检查项，程序生成核查步骤；本工具没有读取实时CI和本次变更清单，不能把任务表或历史文档当作发布通过证明。",
        "sections": ["发布范围", "已具备条件", "阻塞与缺失证据", "发布与回退步骤"],
    },
]


def main():
    settings, scope = service.scope_for()
    if len(settings.allowed_chat_ids) != 1:
        raise RuntimeError("请选择唯一的测试项目后执行文档初始化")
    chat = next(iter(settings.allowed_chat_ids))
    with SessionLocal() as session:
        existing = set(
            session.scalars(
                select(EngineeringSkill.slug).where(EngineeringSkill.scope == scope)
            )
        )
    for spec in CATALOG:
        if spec["slug"] not in existing:
            service.save_skill(
                SkillInput(**spec, expected_revision=0), "bootstrap:repository"
            )
            print("draft_created", spec["slug"])
    for name in (
        "业务会话与问答上下文.md",
        "EXECUTION_FLOW.md",
        "conversation-two-way-sync.md",
    ):
        content = (Path("docs") / name).read_text(encoding="utf-8")
        identifier = uuid5(NAMESPACE_URL, scope + "/engineering-doc/" + name)
        with SessionLocal() as session:
            exists = session.get(EngineeringDocument, identifier)
        if not exists:
            service.save_document(
                identifier,
                DocumentInput(
                    chat_id=chat,
                    title=name,
                    content=content[:80000],
                    expected_revision=0,
                ),
                "bootstrap:repository",
            )
            print("repository_document_imported", name)


if __name__ == "__main__":
    main()
