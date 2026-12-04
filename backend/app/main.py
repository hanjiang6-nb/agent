from fastapi import FastAPI

from app.api.router import router


app = FastAPI(title="Agent Workbench")

app.include_router(router)
