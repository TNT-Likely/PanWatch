"""Authenticated, session-bound file import endpoints."""

from collections.abc import Callable
from hashlib import sha256
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.modules.portfolio.source_import import apply_import, prepare_import
from src.modules.portfolio.source_import_files import MAX_SOURCE_BYTES, MAX_SOURCE_ROWS, SourceFileError, parse_source
from src.platform.persistence.database import get_db
from src.platform.persistence.models import SourceImportBinding
from src.web.errors import api_error


class PreviewRequest(BaseModel):
    source: Literal["tradingview", "ghostfolio", "ibkr", "futu"]
    text: str = Field(max_length=MAX_SOURCE_BYTES)
    market_overrides: dict[str, Literal["CN", "HK", "US"]] = Field(default_factory=dict, max_length=MAX_SOURCE_ROWS)
    selected: list[str] | None = Field(default=None, max_length=MAX_SOURCE_ROWS)
    watch_only: list[str] = Field(default_factory=list, max_length=MAX_SOURCE_ROWS)
    rebind: list[str] = Field(default_factory=list, max_length=MAX_SOURCE_ROWS)


class ApplyRequest(BaseModel):
    preview_id: str = Field(min_length=1, max_length=64)


def _busy(exc: OperationalError):
    if "locked" in str(exc.orig).lower():
        raise api_error(409, "source_import_busy", "另一个保存操作正在进行，请重试") from exc
    raise exc


def create_router(*, get_current_user: Callable[..., str | None], get_jwt_secret: Callable[[], str]) -> APIRouter:
    """Wire the portfolio API to instance authentication at the composition root."""
    router = APIRouter()

    def _owner(request: Request, user=Depends(get_current_user)) -> str:
        authorization = request.headers.get("Authorization", "").split()
        if user is None or len(authorization) != 2:
            raise api_error(401, "auth_required", "请先初始化密码并登录")
        return sha256(authorization[1].encode()).hexdigest()

    @router.post("/preview")
    def preview(request: PreviewRequest, owner: str = Depends(_owner), db: Session = Depends(get_db)):
        try:
            rows = parse_source(request.source, request.text)
            return prepare_import(
                db, request.source, rows, owner=owner, secret=get_jwt_secret(), overrides=request.market_overrides,
                selected=request.selected, watch_only=set(request.watch_only), rebind=set(request.rebind),
            )
        except SourceFileError as exc:
            raise api_error(422, "source_import_bad_file", str(exc)) from exc
        except OperationalError as exc:
            db.rollback()
            _busy(exc)


    @router.post("/apply")
    def apply(request: ApplyRequest, owner: str = Depends(_owner), db: Session = Depends(get_db)):
        try:
            return apply_import(db, request.preview_id, owner)
        except OperationalError as exc:
            db.rollback()
            _busy(exc)


    @router.delete("/bindings/{target_id}")
    def detach(target_id: int, _authenticated: str = Depends(_owner), db: Session = Depends(get_db)):
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            binding = db.scalar(select(SourceImportBinding).where(SourceImportBinding.account_id == target_id))
            if binding is None:
                raise api_error(404, "source_import_binding_missing", "来源账户不存在")
            binding.active = False
            db.commit()
            return {"detached": True}
        except OperationalError as exc:
            db.rollback()
            _busy(exc)

    return router
