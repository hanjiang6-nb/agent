"""仅用于首次接管已经执行旧 001 SQL 的数据库，不用于普通升级。"""
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from app.db.connection import engine


def main():
    config = Config("alembic.ini")
    baseline = ScriptDirectory.from_config(config).get_revision("0001_initial_runs")
    metadata = baseline.module.baseline_metadata()
    with engine.begin() as connection:
        inspector = inspect(connection)
        if not inspector.has_table("runs", schema="app"):
            raise RuntimeError("没有旧任务表，请使用 alembic upgrade head")
        if inspector.has_table("alembic_version", schema="app"):
            raise RuntimeError("已有版本表，拒绝再次接管；请检查 alembic current")

        migration_context = MigrationContext.configure(connection, opts={
            "include_schemas": True,
            "include_name": lambda name, kind, parents: name == "app" if kind == "schema" else True,
            "compare_type": True,
            "compare_server_default": True,
            "version_table_schema": "app",
        })
        differences = compare_metadata(migration_context, metadata)
        check_names = {item["name"] for item in inspector.get_check_constraints("runs", schema="app")}
        if differences or check_names != {"runs_goal_length", "runs_status_valid"}:
            raise RuntimeError("旧表结构不匹配，已停止接管，请先审查差异")

        # 基线确认与增量迁移共用事务，升级失败则一起回滚。
        config.attributes["connection"] = connection
        command.stamp(config, "0001_initial_runs")
        command.upgrade(config, "head")
    print("旧表已接入 Alembic 并升级至 0002_run_execution，保留原有数据。")


if __name__ == "__main__":
    main()
