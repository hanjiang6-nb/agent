import os

from sqlalchemy import URL, create_engine, func, select


database_url = URL.create(
    drivername="postgresql+psycopg",
    username=os.environ["DB_USER"],
    password=os.environ["DB_PASSWORD"],
    host=os.environ["DB_HOST"],
    port=int(os.environ["DB_PORT"]),
    database=os.environ["DB_NAME"],
)

engine = create_engine(
    database_url,
    pool_pre_ping=True,
    hide_parameters=True,
    connect_args={"connect_timeout": 3},
)


def get_database_info() -> dict[str, str]:
    with engine.connect() as connection:
        result = connection.execute(select(
            func.current_database().label("database_name"),
            func.current_user().label("database_user"),
        ))

        return dict(result.mappings().one())
