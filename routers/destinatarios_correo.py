import hmac
import logging
import os

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.connection import get_db

router = APIRouter(prefix="/api", tags=["Destinatarios de correo"])
logger = logging.getLogger("uvicorn.error")


class DestinatarioCorreoOutput(BaseModel):
    id: str
    nombre: str | None
    email: str


class DestinatariosCorreoOutput(BaseModel):
    total: int
    datos: list[DestinatarioCorreoOutput]


def validar_credencial_interna(
    x_email_admin_key: str | None = Header(default=None),
) -> None:
    expected = os.getenv("EMAIL_ADMIN_API_KEY")
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="La consulta administrativa de destinatarios no está habilitada.",
        )

    provided = x_email_admin_key or ""
    if not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Credencial interna inválida.")


@router.get(
    "/destinatarios-correo",
    response_model=DestinatariosCorreoOutput,
    dependencies=[Depends(validar_credencial_interna)],
)
def listar_destinatarios_correo(
    db: Session = Depends(get_db),
) -> DestinatariosCorreoOutput:
    try:
        rows = db.execute(
            text(
                """
                SELECT id::text AS id, nombre, email
                FROM public.destinatarios_correo
                WHERE activo IS TRUE
                ORDER BY nombre NULLS LAST, email, id
                """
            )
        ).mappings().all()
    except SQLAlchemyError as error:
        logger.error(
            "Recipient lookup failed (error_type=%s)",
            type(error).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="No fue posible consultar los destinatarios.",
        ) from None

    datos = [
        DestinatarioCorreoOutput(
            id=str(row["id"]),
            nombre=row["nombre"],
            email=row["email"],
        )
        for row in rows
    ]
    return DestinatariosCorreoOutput(total=len(datos), datos=datos)
