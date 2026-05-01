"""审批页面 WebSocket 事件分发。

本模块提供“全局连接 + 审批单订阅”的最小实时事件能力：
1. 浏览器进入工作区后只建立一个 WebSocket 连接；
2. 详情页切换时只发送 subscribe / unsubscribe 消息；
3. 申请人补充材料后，服务端只向订阅了对应 ticket 的连接广播版本更新。
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from threading import Lock

from fastapi import WebSocket

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ApprovalRealtimeSubscription:
    """审批实时订阅标识。"""

    company_id: str
    ticket_id: str


class ApprovalRealtimeHub:
    """审批 WebSocket 连接管理器。

    应用层审批接口目前是同步函数（FastAPI threadpool 执行），而 WebSocket 发送是异步 IO。
    这里通过 `run_coroutine_threadsafe` 把“同步审批动作里的广播请求”安全投递到
    WebSocket 所在事件循环，避免在同步线程里直接 await。
    """

    def __init__(self) -> None:
        self._subscriptions: dict[ApprovalRealtimeSubscription, set[WebSocket]] = defaultdict(set)
        self._socket_subscriptions: dict[WebSocket, set[ApprovalRealtimeSubscription]] = (
            defaultdict(set)
        )
        self._lock = Lock()
        self._event_loop: asyncio.AbstractEventLoop | None = None

    async def register_connection(self, *, websocket: WebSocket) -> None:
        """登记一个已通过鉴权的全局 WebSocket 连接。"""

        with self._lock:
            self._event_loop = asyncio.get_running_loop()
        await websocket.send_json({"event_type": "approval.events.connected"})

    async def subscribe(
        self,
        *,
        websocket: WebSocket,
        company_id: str,
        ticket_id: str,
    ) -> None:
        """把一个全局连接加入指定审批单的事件订阅。"""

        subscription = ApprovalRealtimeSubscription(company_id=company_id, ticket_id=ticket_id)
        with self._lock:
            # 同一个浏览器连接可以订阅多张审批单；set 天然去重，避免 React
            # Strict Mode 或路由重放导致重复广播。
            self._subscriptions[subscription].add(websocket)
            self._socket_subscriptions[websocket].add(subscription)
            self._event_loop = asyncio.get_running_loop()
        await websocket.send_json(
            {
                "event_type": "approval.events.subscribed",
                "ticket_id": ticket_id,
            }
        )

    async def unsubscribe(
        self,
        *,
        websocket: WebSocket,
        company_id: str,
        ticket_id: str,
    ) -> None:
        """取消一个连接上的指定审批单订阅。"""

        subscription = ApprovalRealtimeSubscription(company_id=company_id, ticket_id=ticket_id)
        with self._lock:
            self._remove_subscription_locked(websocket=websocket, subscription=subscription)
        await websocket.send_json(
            {
                "event_type": "approval.events.unsubscribed",
                "ticket_id": ticket_id,
            }
        )

    def unregister_connection(self, *, websocket: WebSocket) -> None:
        """移除连接上的全部订阅。"""

        with self._lock:
            self._drop_websocket_locked(websocket)

    async def register(
        self,
        *,
        websocket: WebSocket,
        company_id: str,
        ticket_id: str,
    ) -> None:
        """兼容旧的单审批单连接入口，内部等效于登记连接后再订阅。"""

        await self.register_connection(websocket=websocket)
        await self.subscribe(websocket=websocket, company_id=company_id, ticket_id=ticket_id)

    def unregister(
        self,
        *,
        websocket: WebSocket,
        company_id: str,
        ticket_id: str,
    ) -> None:
        subscription = ApprovalRealtimeSubscription(company_id=company_id, ticket_id=ticket_id)
        with self._lock:
            self._remove_subscription_locked(websocket=websocket, subscription=subscription)

    def publish_material_updated(
        self,
        *,
        company_id: str,
        ticket_id: str,
        ticket_version: int,
        updated_by: str,
        updated_at: str,
        change_summary: str,
    ) -> None:
        """广播“审批材料已更新”事件。

        该方法可从同步审批流程直接调用；如果当前没有活跃事件循环或没有订阅者，
        直接返回，不阻塞审批主链路。
        """

        event_loop = self._event_loop
        if event_loop is None:
            return
        subscription = ApprovalRealtimeSubscription(company_id=company_id, ticket_id=ticket_id)
        with self._lock:
            if not self._subscriptions.get(subscription):
                return
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._broadcast_material_updated(
                    company_id=company_id,
                    ticket_id=ticket_id,
                    ticket_version=ticket_version,
                    updated_by=updated_by,
                    updated_at=updated_at,
                    change_summary=change_summary,
                ),
                event_loop,
            )
        except RuntimeError:
            logger.debug("approval realtime event loop is not available", exc_info=True)
            return
        future.add_done_callback(self._consume_publish_result)

    async def _broadcast_material_updated(
        self,
        *,
        company_id: str,
        ticket_id: str,
        ticket_version: int,
        updated_by: str,
        updated_at: str,
        change_summary: str,
    ) -> None:
        subscription = ApprovalRealtimeSubscription(company_id=company_id, ticket_id=ticket_id)
        with self._lock:
            subscribers = tuple(self._subscriptions.get(subscription, set()))
        if not subscribers:
            return

        stale_connections: list[WebSocket] = []
        payload = {
            "event_type": "approval.material_updated",
            "ticket_id": ticket_id,
            "ticket_version": ticket_version,
            "updated_by": updated_by,
            "updated_at": updated_at,
            "change_summary": change_summary,
        }
        for websocket in subscribers:
            try:
                await websocket.send_json(payload)
            except Exception:
                stale_connections.append(websocket)
        if stale_connections:
            with self._lock:
                for websocket in stale_connections:
                    self._drop_websocket_locked(websocket)

    def _consume_publish_result(self, future: asyncio.Future[None]) -> None:
        try:
            future.result()
        except Exception:
            logger.warning("approval realtime publish failed", exc_info=True)

    def _remove_subscription_locked(
        self,
        *,
        websocket: WebSocket,
        subscription: ApprovalRealtimeSubscription,
    ) -> None:
        subscribers = self._subscriptions.get(subscription)
        if subscribers is not None:
            subscribers.discard(websocket)
            if not subscribers:
                self._subscriptions.pop(subscription, None)

        socket_subscriptions = self._socket_subscriptions.get(websocket)
        if socket_subscriptions is None:
            return
        socket_subscriptions.discard(subscription)
        if not socket_subscriptions:
            self._socket_subscriptions.pop(websocket, None)

    def _drop_websocket_locked(self, websocket: WebSocket) -> None:
        # 连接断开时必须从“订阅 -> 连接”和“连接 -> 订阅”两张表同时清理。
        # 否则后续广播仍会尝试给已关闭连接发消息，并且连接对象也无法被释放。
        subscriptions = tuple(self._socket_subscriptions.pop(websocket, set()))
        for subscription in subscriptions:
            subscribers = self._subscriptions.get(subscription)
            if subscribers is None:
                continue
            subscribers.discard(websocket)
            if not subscribers:
                self._subscriptions.pop(subscription, None)


approval_realtime_hub = ApprovalRealtimeHub()


__all__ = ["approval_realtime_hub"]
