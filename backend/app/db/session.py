from sqlalchemy.orm import sessionmaker

from app.db.connection import engine


# 共享工厂，不共享 Session；每次数据库操作单独创建会话。
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
