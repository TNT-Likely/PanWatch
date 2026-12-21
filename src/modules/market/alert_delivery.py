"""Durable per-channel price-alert delivery with expiring worker leases.

Delivery is at least once: a provider may accept before the process crashes.
The stable event ID is included in content; providers without idempotency can
still receive a duplicate. Credentials are loaded only when sending.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import and_, case, or_, select, update

from src.modules.mobile.push import mobile_routes, relay, withdraw_pending
from src.platform.notifications.notifier import NotifierManager
from src.platform.markets.scope import active_scope, require_current_scope, require_enabled
from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import MobileDevice, MobilePushRoute, NotifyChannel, PriceAlertDelivery, PriceAlertHit, Stock


def _hits_in(markets):
    return select(PriceAlertHit.id).join(Stock, Stock.id == PriceAlertHit.stock_id).where(Stock.market.in_(markets))


def suppress_closed_markets(db, markets):
    """Invalidate unsent records in the preference transaction, including active leases."""
    if not markets:
        return
    affected = db.query(PriceAlertDelivery).filter(
        PriceAlertDelivery.hit_id.in_(_hits_in(markets)),
        PriceAlertDelivery.status.in_(("pending", "retry", "failed", "blocked", "sending")),
    ).all()
    for row in affected:
        row.error_code = "market_disabled"
        if row.status != "sending":
            row.status = "suppressed"
            row.next_attempt_at = None
    db.flush()
    for hit_id in {row.hit_id for row in affected}:
        update_hit_receipt(db, hit_id)


def _delivery_market(db, row):
    return db.scalar(select(Stock.market).join(PriceAlertHit, PriceAlertHit.stock_id == Stock.id)
                     .where(PriceAlertHit.id == row.hit_id))


def now_utc():
    return datetime.now(UTC).replace(tzinfo=None)


def enqueue(db, hit, rule, title, content):
    """Called inside the hit + inbox transaction. Never commits or sends."""
    ids = list(dict.fromkeys(rule.notify_channel_ids or []))
    if not ids and rule.mobile_request_id is None:
        ids = [c.id for c in db.query(NotifyChannel).filter_by(enabled=True, is_default=True).all()]
    routes = mobile_routes(db)
    for route in routes:
        db.add(PriceAlertDelivery(
            hit_id=hit.id, mobile_push_route_id=route.id, channel_key=f"mobile:{route.id}",
            event_id=str(uuid4()), title="", content="", status="pending", next_attempt_at=now_utc(),
        ))
    for channel_id in ids or ([] if routes else [None]):
        key = str(channel_id) if channel_id is not None else "unconfigured"
        event_id = f"price-alert:{hit.id}:{key}:{uuid4().hex}"
        db.add(PriceAlertDelivery(
            hit_id=hit.id, channel_id=channel_id, channel_key=key,
            event_id=event_id, title=title, content=f"{content}\n\nEvent ID: {event_id}",
            status="pending" if channel_id is not None else "blocked",
            error_code="" if channel_id is not None else "channel_missing",
            next_attempt_at=now_utc() if channel_id is not None else None,
        ))


def serialize(row):
    def iso(value):
        return value.replace(tzinfo=UTC).isoformat() if value else None
    return {"id": row.id, "event_id": row.event_id, "channel_id": row.channel_id,
            "status": row.status, "attempts": row.attempts, "max_attempts": row.max_attempts,
            "next_attempt_at": iso(row.next_attempt_at), "delivered_at": iso(row.delivered_at),
            "error_code": row.error_code}


def update_hit_receipt(db, hit_id):
    rows = db.query(PriceAlertDelivery).filter_by(hit_id=hit_id).all()
    hit = db.get(PriceAlertHit, hit_id)
    if hit is not None and rows:
        hit.notify_success = all(r.status == "delivered" for r in rows)
        # Safe codes only; provider errors can contain tokens, URLs or body data.
        hit.notify_error = "" if hit.notify_success else ",".join(sorted({r.error_code or r.status for r in rows if r.status != "delivered"}))


def _mobile_route(db, row):
    if row.mobile_push_route_id is None:
        return None
    route = db.get(MobilePushRoute, row.mobile_push_route_id)
    if route is None or route.retired_at is not None or not route.submit_token or not route.gateway_route_id:
        return None
    device = db.get(MobileDevice, route.device_id)
    if device is None or device.revoked_at is not None or device.expires_at <= int(time.time()):
        return None
    return route


def retry_delivery(db, delivery_id):
    row = db.get(PriceAlertDelivery, delivery_id)
    if row is None:
        raise LookupError("delivery_not_found")
    if row.status not in {"retry", "failed", "blocked"}:
        raise ValueError("delivery_not_retryable")
    scope = active_scope(db)
    require_enabled(require_current_scope(db, scope), _delivery_market(db, row) or "")
    channel = db.get(NotifyChannel, row.channel_id) if row.channel_id is not None else None
    if (channel is None or not channel.enabled) and _mobile_route(db, row) is None:
        raise ValueError("delivery_channel_unavailable")
    # Conditional update prevents a manual retry from stealing an active lease.
    changed = db.execute(update(PriceAlertDelivery).where(
        PriceAlertDelivery.id == row.id, PriceAlertDelivery.status.in_(["retry", "failed", "blocked"])
    ).values(status="pending", error_code="", next_attempt_at=now_utc(),
             max_attempts=PriceAlertDelivery.attempts + 5, lease_token="", lease_until=None)).rowcount
    if not changed:
        raise ValueError("delivery_not_retryable")
    db.expire_all()
    update_hit_receipt(db, row.hit_id)
    db.commit()
    return serialize(db.get(PriceAlertDelivery, delivery_id))


class AlertDeliveryWorker:
    def __init__(self, session_factory=None):
        self.session_factory = session_factory or SessionLocal

    def claim(self):
        now = now_utc()
        due = or_(
            and_(PriceAlertDelivery.status.in_(["pending", "retry"]), PriceAlertDelivery.next_attempt_at <= now),
            and_(PriceAlertDelivery.status == "sending", PriceAlertDelivery.lease_until <= now),
        )
        with self.session_factory() as db:
            scope = active_scope(db)
            # Finish expired paused leases even if that market stays disabled.
            paused = db.query(PriceAlertDelivery).filter(
                PriceAlertDelivery.status == "sending",
                PriceAlertDelivery.lease_until <= now,
                PriceAlertDelivery.error_code == "market_disabled",
            ).all()
            for row in paused:
                row.status = "suppressed"
                row.lease_token = ""
                row.lease_until = None
                row.next_attempt_at = None
            db.flush()
            for hit_id in {row.hit_id for row in paused}:
                update_hit_receipt(db, hit_id)
            due = and_(due, PriceAlertDelivery.hit_id.in_(_hits_in(scope.enabled_ids)),
                       PriceAlertDelivery.error_code != "market_disabled")
            # Recover even the final expired attempt without sending forever.
            exhausted = db.query(PriceAlertDelivery).filter(due, PriceAlertDelivery.attempts >= PriceAlertDelivery.max_attempts).all()
            for row in exhausted:
                changed = db.execute(update(PriceAlertDelivery).where(
                    PriceAlertDelivery.id == row.id, due,
                    PriceAlertDelivery.attempts >= PriceAlertDelivery.max_attempts,
                ).values(status="failed", error_code="attempts_exhausted", lease_token="", lease_until=None, next_attempt_at=None)).rowcount
                if changed:
                    db.expire_all()
                    update_hit_receipt(db, row.hit_id)
            db.commit()
            require_current_scope(db, scope)
            row = db.query(PriceAlertDelivery).filter(due, PriceAlertDelivery.attempts < PriceAlertDelivery.max_attempts).order_by(PriceAlertDelivery.id).first()
            if row is None:
                return None
            token = uuid4().hex
            changed = db.execute(update(PriceAlertDelivery).where(PriceAlertDelivery.id == row.id, due).values(
                status="sending", lease_token=token, lease_until=now + timedelta(seconds=90),
                attempts=PriceAlertDelivery.attempts + 1,
            )).rowcount
            if not changed:
                db.rollback()
                return None
            db.commit()
            db.refresh(row)
            if row.mobile_push_route_id is not None:
                route = _mobile_route(db, row)
                return {
                    "id": row.id, "hit_id": row.hit_id, "token": token, "channel_type": "mobile_push",
                    "event_id": row.event_id, "gateway_route_id": route.gateway_route_id if route else None,
                    "submit_token": route.submit_token if route else None,
                    "available": bool(route and db.get(PriceAlertHit, row.hit_id)),
                }
            channel = db.get(NotifyChannel, row.channel_id) if row.channel_id is not None else None
            return {"id": row.id, "hit_id": row.hit_id, "token": token,
                    "title": row.title, "content": row.content,
                    "channel_type": channel.type if channel else None,
                    "config": dict(channel.config or {}) if channel else {},
                    "available": bool(channel and channel.enabled and db.get(PriceAlertHit, row.hit_id))}

    def finish(self, claim, *, ok=False, error=""):
        with self.session_factory() as db:
            row = db.get(PriceAlertDelivery, claim["id"])
            if row is None or row.status != "sending" or row.lease_token != claim["token"]:
                return
            now = now_utc()
            status = "delivered" if ok else "blocked" if error == "channel_unavailable" else "failed" if row.attempts >= row.max_attempts else "retry"
            if not ok and error == "market_disabled":
                status, error = "suppressed", "market_disabled"
            next_at = now + timedelta(seconds=min(1800, 30 * 2 ** min(row.attempts - 1, 6))) if status == "retry" else None
            if not ok:
                # A close can mark this lease after its row was read. Use the marker in the UPDATE.
                closed = PriceAlertDelivery.error_code == "market_disabled"
                status = case((closed, "suppressed"), else_=status)
                error = case((closed, "market_disabled"), else_=error)
                next_at = case((closed, None), else_=next_at)
            changed = db.execute(update(PriceAlertDelivery).where(
                PriceAlertDelivery.id == row.id, PriceAlertDelivery.status == "sending",
                PriceAlertDelivery.lease_token == claim["token"],
            ).values(status=status, error_code=error, delivered_at=now if ok else None,
                     next_attempt_at=next_at, lease_token="", lease_until=None)).rowcount
            if changed:
                db.expire_all()
                update_hit_receipt(db, claim["hit_id"])
            db.commit()

    def can_send(self, claim):
        with self.session_factory() as db:
            row = db.get(PriceAlertDelivery, claim["id"])
            return bool(
                row and row.status == "sending" and row.lease_token == claim["token"]
                and row.error_code != "market_disabled"
                and active_scope(db).contains(_delivery_market(db, row) or "")
            )

    async def drain(self, limit=5):
        processed = 0
        for _ in range(limit):
            claim = await asyncio.to_thread(self.claim)
            if claim is None:
                break
            if not await asyncio.to_thread(self.can_send, claim):
                self.finish(claim, error="market_disabled")
            elif not claim["available"]:
                self.finish(claim, error="channel_unavailable")
            elif claim["channel_type"] == "mobile_push":
                error = await asyncio.to_thread(
                    relay, claim["event_id"], claim["gateway_route_id"], claim["submit_token"],
                )
                self.finish(claim, ok=not error, error=error)
            else:
                manager = NotifierManager()
                manager.add_channel(claim["channel_type"], claim["config"])
                try:
                    result = await asyncio.wait_for(manager.notify_with_result(claim["title"], claim["content"]), timeout=45)
                    self.finish(claim, ok=bool(result.get("success")), error="" if result.get("success") else "channel_send_failed")
                except TimeoutError:
                    self.finish(claim, error="delivery_timeout")
                except Exception:
                    self.finish(claim, error="channel_send_failed")
                # Cancellation/process death leaves the lease for recovery.
            processed += 1
        await asyncio.to_thread(withdraw_pending, self.session_factory)
        return {"processed": processed}
