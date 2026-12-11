from fastapi import FastAPI

from app.api.router import router
from app.core.observability import configure_logging


configure_logging()
app = FastAPI(title="Agent Workbench")

app.include_router(router)
