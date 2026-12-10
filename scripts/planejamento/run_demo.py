"""Local-only runner for the archived standalone dashboard."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from routers.planejamento_router import router

app = FastAPI(title="Demonstração do Planejamento CORUJA")
app.include_router(router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:4300").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8010
uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
