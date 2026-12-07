from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import EjecucionRobot
from routers.schemas import EjecucionesResumenOutput

router = APIRouter(prefix="/api", tags=["Ejecuciones Robot"])


def serializar_ejecucion(ejecucion: EjecucionRobot) -> dict:
    duracion_segundos = None
    if ejecucion.fecha_fin:
        inicio = ejecucion.fecha_inicio
        termino = ejecucion.fecha_fin
        if inicio.tzinfo is None and termino.tzinfo is not None:
            inicio = inicio.replace(tzinfo=termino.tzinfo)
        elif termino.tzinfo is None and inicio.tzinfo is not None:
            termino = termino.replace(tzinfo=inicio.tzinfo)
        duracion = (termino - inicio).total_seconds()
        if duracion >= 0:
            duracion_segundos = int(duracion)

    return {
        "id": ejecucion.id,
        "clave_ejecucion": ejecucion.clave_ejecucion,
        "origen": ejecucion.origen,
        "computador": ejecucion.computador,
        "fecha_inicio": ejecucion.fecha_inicio,
        "fecha_fin": ejecucion.fecha_fin,
        "fecha_creacion": ejecucion.fecha_creacion,
        "estado": ejecucion.estado,
        "mensaje": ejecucion.mensaje,
        "estaciones_procesadas": ejecucion.estaciones_procesadas,
        "alertas_detectadas": ejecucion.alertas_detectadas,
        "semaforo_global": ejecucion.semaforo_global,
        "semaforos": ejecucion.semaforos,
        "totem_exp_epoch": ejecucion.totem_exp_epoch,
        "duracion_segundos": duracion_segundos,
    }


def consultar_ejecuciones(
    db: Session,
    fecha_desde: Optional[datetime],
    fecha_hasta: Optional[datetime],
    estado: Optional[str],
    busqueda: Optional[str],
    limite: int,
    offset: int = 0,
) -> tuple[int, list[EjecucionRobot]]:
    filtros = []

    if fecha_desde:
        filtros.append(EjecucionRobot.fecha_inicio >= fecha_desde)
    if fecha_hasta:
        filtros.append(EjecucionRobot.fecha_inicio <= fecha_hasta)
    if estado:
        filtros.append(EjecucionRobot.estado.ilike(f"%{estado}%"))
    if busqueda:
        patron = f"%{busqueda}%"
        filtros.append(
            EjecucionRobot.clave_ejecucion.ilike(patron)
            | EjecucionRobot.mensaje.ilike(patron)
            | EjecucionRobot.computador.ilike(patron)
        )

    total = db.scalar(
        select(func.count()).select_from(EjecucionRobot).where(*filtros)
    ) or 0
    consulta = (
        select(EjecucionRobot)
        .where(*filtros)
        .order_by(EjecucionRobot.fecha_inicio.desc(), EjecucionRobot.id.desc())
        .offset(offset)
        .limit(limite)
    )
    return total, list(db.scalars(consulta).all())


@router.get("/ejecuciones")
def listar_ejecuciones(
    fecha_desde: Optional[datetime] = None,
    fecha_hasta: Optional[datetime] = None,
    estado: Optional[str] = None,
    busqueda: Optional[str] = None,
    limite: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    total, registros = consultar_ejecuciones(
        db, fecha_desde, fecha_hasta, estado, busqueda, limite, offset
    )
    return {
        "total": total,
        "limite": limite,
        "offset": offset,
        "datos": [serializar_ejecucion(r) for r in registros],
    }


@router.get("/logs")
def listar_logs(
    fecha_desde: Optional[datetime] = None,
    fecha_hasta: Optional[datetime] = None,
    estado: Optional[str] = None,
    busqueda: Optional[str] = None,
    limite: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    total, registros = consultar_ejecuciones(
        db, fecha_desde, fecha_hasta, estado, busqueda, limite, offset
    )
    return {
        "total": total,
        "limite": limite,
        "offset": offset,
        "datos": [serializar_ejecucion(r) for r in registros],
    }

@router.get("/ejecuciones/resumen", response_model=EjecucionesResumenOutput)
def resumen_ejecuciones(db: Session = Depends(get_db)) -> EjecucionesResumenOutput:
    """Resume los registros históricos de RocketBot sin consultar telemetría de equipos."""
    metricas = db.execute(
        select(
            func.count(EjecucionRobot.id),
            func.coalesce(func.sum(EjecucionRobot.alertas_detectadas), 0),
            func.coalesce(
                func.sum(
                    case(
                        (func.lower(EjecucionRobot.estado).like("%complet%"), 1),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (func.lower(EjecucionRobot.estado).like("%fall%"), 1),
                        else_=0,
                    )
                ),
                0,
            ),
        )
    ).one()
    ultima = db.scalar(
        select(EjecucionRobot)
        .order_by(EjecucionRobot.fecha_inicio.desc(), EjecucionRobot.id.desc())
        .limit(1)
    )
    ultimo_equipo = (
        ultima.computador.strip()
        if ultima and ultima.computador and ultima.computador.strip()
        else None
    )
    return EjecucionesResumenOutput(
        total=metricas[0],
        alertas_detectadas=metricas[1],
        exitosas=metricas[2],
        fallidas=metricas[3],
        ultimo_equipo=ultimo_equipo,
        ultima_ejecucion=serializar_ejecucion(ultima) if ultima else None,
    )
