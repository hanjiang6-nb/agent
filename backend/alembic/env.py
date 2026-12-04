from alembic import context

from app.db.base import Base
from app.db.connection import database_url, engine
from app.models import Run  # noqa: F401 -- 注册模型元数据


config = context.config
target_metadata = Base.metadata


def include_name(name, type_, parent_names):
    if type_ == "schema":
        return name == "app"
    return True


def configure(connection=None):
    options = {
        "target_metadata": target_metadata,
        "include_schemas": True,
        "include_name": include_name,
        "compare_type": True,
        "compare_server_default": True,
        "version_table_schema": "app",
    }
    if connection is not None:
        context.configure(connection=connection, **options)
    else:
        context.configure(url=database_url, literal_binds=True, **options)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    configure()
elif config.attributes.get("connection") is not None:
    configure(config.attributes["connection"])
else:
    with engine.connect() as connection:
        configure(connection)
