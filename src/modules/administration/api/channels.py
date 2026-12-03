from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from pydantic import BaseModel

from src.platform.persistence.database import get_db
from src.platform.persistence.models import NotifyChannel
from src.platform.notifications.notifier import NotifierManager, CHANNEL_TYPES
from src.web.errors import api_error

router = APIRouter()


class ChannelCreate(BaseModel):
    name: str
    type: str = "telegram"
    config: dict = {}
    enabled: bool = True
    is_default: bool = False


class ChannelUpdate(BaseModel):
    name: str | None = None
    type: str | None = None
    config: dict | None = None
    enabled: bool | None = None
    is_default: bool | None = None


class ChannelResponse(BaseModel):
    id: int
    name: str
    type: str
    config: dict
    enabled: bool
    is_default: bool

    class Config:
        from_attributes = True


@router.get("", response_model=list[ChannelResponse])
def list_channels(db: Session = Depends(get_db)):
    return db.query(NotifyChannel).order_by(NotifyChannel.id).all()


@router.get("/types")
def list_channel_types():
    """返回支持的渠道类型及其字段"""
    return CHANNEL_TYPES


@router.post("", response_model=ChannelResponse)
def create_channel(body: ChannelCreate, db: Session = Depends(get_db)):
    if body.is_default:
        db.query(NotifyChannel).update({"is_default": False})
    channel = NotifyChannel(**body.model_dump())
    db.add(channel)
    db.commit()
    db.refresh(channel)
    return channel


@router.put("/{channel_id}", response_model=ChannelResponse)
def update_channel(channel_id: int, body: ChannelUpdate, db: Session = Depends(get_db)):
    channel = db.query(NotifyChannel).filter(NotifyChannel.id == channel_id).first()
    if not channel:
        raise api_error(404, "channel_not_found", "通知渠道不存在")

    data = body.model_dump(exclude_unset=True)
    if data.get("is_default"):
        db.query(NotifyChannel).update({"is_default": False})

    for key, value in data.items():
        setattr(channel, key, value)

    db.commit()
    db.refresh(channel)
    return channel


@router.delete("/{channel_id}")
def delete_channel(channel_id: int, db: Session = Depends(get_db)):
    channel = db.query(NotifyChannel).filter(NotifyChannel.id == channel_id).first()
    if not channel:
        raise api_error(404, "channel_not_found", "通知渠道不存在")
    db.delete(channel)
    db.commit()
    return {"ok": True}


@router.post("/{channel_id}/test")
async def test_channel(channel_id: int, db: Session = Depends(get_db)):
    """发送测试通知"""
    from src.modules.administration.onboarding import channel_fingerprint, record_check
    channel = db.query(NotifyChannel).filter(NotifyChannel.id == channel_id).first()
    if not channel:
        raise api_error(404, "channel_not_found", "通知渠道不存在")

    identity = channel_fingerprint(channel)

    notifier = NotifierManager()
    try:
        notifier.add_channel(channel.type, channel.config or {})
    except Exception as exc:
        record_check(db, "channel", channel.id, identity, False)
        raise api_error(400, "channel_config_invalid", "通知渠道配置无效") from exc

    from src.platform.language import resolve_report_language

    english = resolve_report_language(db) == "en-US"
    try:
        result = await notifier.notify_with_result(
            title="Test notification" if english else "测试通知",
            content=(
                "This PanWatch test confirms that the notification channel is configured correctly."
                if english
                else "这是一条来自盯盘侠的测试通知，如果您收到此消息说明通知渠道配置正确。"
            ),
            bypass_quiet_hours=True,
        )
    except Exception as exc:
        record_check(db, "channel", channel.id, identity, False)
        raise api_error(500, "channel_test_failed", _failure_message(exc, english)) from exc

    # 群组升级为超级群后旧 chat_id 失效：Telegram 会给出新的 chat_id，
    # 这里把它写回渠道配置，避免用户每次都要手工改。
    migrated_chat_id = _persist_telegram_migration(db, channel, notifier)
    if migrated_chat_id:
        # 指纹包含渠道配置：迁移后 chat_id 变了，必须用新指纹记录校验结果，
        # 否则 onboarding 的 verified() 会拿旧指纹比对，误判为“未验证”。
        identity = channel_fingerprint(channel)

    if result.get("success"):
        record_check(db, "channel", channel.id, identity, True)
        if migrated_chat_id:
            message = (
                f"Telegram group was migrated to a supergroup; chat_id updated to {migrated_chat_id}"
                if english
                else f"Telegram 群组已升级为超级群，chat_id 已自动更新为 {migrated_chat_id}"
            )
        else:
            message = "Test notification sent" if english else "测试通知发送成功"
        return {"ok": True, "message": message}
    else:
        record_check(db, "channel", channel.id, identity, False)
        raise api_error(
            500,
            "channel_test_failed",
            _failure_message(result.get("error"), english),
        )


def _failure_message(detail: object, english: bool) -> str:
    """把底层失败原因带进错误信息，别只丢一句“发送失败”。"""
    base = "Test notification failed" if english else "测试通知发送失败"
    text = str(detail or "").strip()
    if not text:
        return base
    return f"{base}: {text}"


def _persist_telegram_migration(
    db: Session, channel: NotifyChannel, notifier: NotifierManager
) -> str:
    """把 Telegram 升级后的新 chat_id 写回渠道配置，返回新 id（没有则空）。"""
    if channel.type != "telegram":
        return ""
    config = dict(channel.config or {})
    new_chat_id = (getattr(notifier, "telegram_migrations", {}) or {}).get(
        str(config.get("chat_id") or "")
    )
    if not new_chat_id or new_chat_id == str(config.get("chat_id") or ""):
        return ""
    config["chat_id"] = new_chat_id
    channel.config = config
    db.commit()
    db.refresh(channel)
    return new_chat_id
