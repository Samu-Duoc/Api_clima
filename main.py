
import os

from fastapi import FastAPI
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from database import models as database_models
from database.connection import test_connection
from routers.clima import router as clima_router
from routers.sismos import router as sismos_router
from routers.recepcion import router as recepcion_router
from routers.ejecuciones import router as ejecuciones_router
from routers.supervisor import router as supervisor_router
from routers.monitor_robot import router as monitor_robot_router


app = FastAPI(
    title="API Clima RPA",
    description="API de consulta y gestión de información climática",
    version="1.0.0",
)


@app.exception_handler(RequestValidationError)
async def handle_request_validation_error(request, exc):
    if not request.url.path.startswith("/api/monitor-robot/v1/"):
        return await request_validation_exception_handler(request, exc)

    safe_errors = [
        {
            key: value
            for key, value in error.items()
            if key not in {"input", "ctx"}
        }
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": safe_errors})


dashboard_origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:3001",
    "http://127.0.0.1:3001",
    "https://dashboard-clima-rho.vercel.app",
]
additional_origins = [
    origin.strip()
    for origin in os.getenv("DASHBOARD_ORIGINS", "").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(dict.fromkeys(dashboard_origins + additional_origins)),
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=[
        "Accept",
        "Authorization",
        "Content-Type",
        "X-API-Key",
        "X-AGENT-API-KEY",
    ],
)

app.include_router(clima_router)
app.include_router(sismos_router)
app.include_router(recepcion_router)
app.include_router(ejecuciones_router)
app.include_router(supervisor_router)
app.include_router(monitor_robot_router)

@app.get("/")
def inicio():
    return {
        "mensaje": "API Clima RPA funcionando"
    }

@app.get("/test-db")
def probar_base_datos():
    try:
        version = test_connection()
        return {
            "estado": "conectado",
            "base_datos": "Neon PostgreSQL",
            "version": version
        }
    except Exception as e:
        return {
            "estado": "error",
            "detalle": str(e)
        }


@app.get("/health")
def salud():
    try:
        test_connection()
        return {"status": "ok", "database": "connected"}
    except Exception:
        return {"status": "degraded", "database": "disconnected"}
