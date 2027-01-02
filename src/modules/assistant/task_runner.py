"""Single-process durable runner for assistant tasks.

The runner is intentionally small and host-owned.  P2 can replace its
``asyncio`` task registry with a queue adapter without changing task/event
contracts or the PanAgent runtime.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from pan_agent import (
    EventType,
    ModelMessage,
    RunLimits,
    RunRequest,
    RunResult,
    RunStatus,
    RuntimeEvent,
)

from src.platform.ai.errors import descriptor_for_code
from src.platform.persistence.database import SessionLocal
from src.platform.tasking.contracts import TaskEventType, TaskStatus
from src.platform.language import resolve_report_language

from .list_counts import is_list_count_question
from .prompt import build_assistant_messages
from .watch_request import inspect_watch_request
from .repository import AssistantRepository
from .result_builder import build_assistant_result
from .service import AssistantService

logger = logging.getLogger(__name__)

ASSISTANT_RUN_TIMEOUT_SECONDS = 180
ASSISTANT_TOOL_TIMEOUT_SECONDS = 120  # Diagnosis includes bounded nested reads and model analysis.
ASSISTANT_MAX_STEPS = 12
ASSISTANT_MAX_TOOL_CALLS = 24
ANSWER_TOKEN_BATCH_CHARS = 128
ANSWER_TOKEN_BATCH_INTERVAL_SECONDS = 0.1

_ERROR_MESSAGES = {
    "run_timeout": "助手响应超时，请稍后重试。",
    "empty_answer": "助手暂时不可用，请稍后重试。",
    "transport_failed": "助手任务执行失败，请稍后重试。",
    "worker_cancelled": "助手任务已停止。",
    "permission_denied": "当前助手权限不允许执行该操作，请在助手设置中调整后重试。",
    "required_tool_call_missing": "未能生成可审批的操作，请重试。",
}


class TaskCancelledError(RuntimeError):
    """Raised at a safe event boundary after a task cancellation request."""


class DurableRuntimeEventSink:
    """Translate runtime facts into durable task events."""

    def __init__(self, service: AssistantService, task_id: int, context_result=None, *, persist=None) -> None:
        self._service = service
        self._task_id = task_id
        self._context_result = context_result
        self._pending_answer_tokens: list[str] = []
        self._pending_answer_chars = 0
        self._last_answer_flush_at = time.monotonic()
        self._persist = persist

    async def _write(self, operation):
        if self._persist is not None:
            return await self._persist(operation)
        # Compatibility for standalone sinks; the durable runner always supplies
        # a worker that owns a fresh session for each completed transaction.
        return await asyncio.to_thread(operation, self._service)

    async def publish(self, event: RuntimeEvent) -> None:
        data = dict(event.data)
        if event.type is EventType.ANSWER_TOKEN:
            token = str(data.get("token") or "")
            if token:
                self._pending_answer_tokens.append(token)
                self._pending_answer_chars += len(token)
            if (
                self._pending_answer_chars >= ANSWER_TOKEN_BATCH_CHARS
                or time.monotonic() - self._last_answer_flush_at
                >= ANSWER_TOKEN_BATCH_INTERVAL_SECONDS
            ):
                await self.flush()
            await asyncio.sleep(0)
            return

        if await self._write(lambda service: service._repository.is_task_cancelled(self._task_id)):
            raise TaskCancelledError("task cancelled")

        await self.flush()
        if event.type is EventType.RUN_CREATED:
            return
        await self._write(lambda service: self._persist_event(service, event.type, data))

    def _persist_event(self, service, event_type, data):
        repository = service._repository
        if event_type is EventType.STEP_UPDATED:
            repository.append_task_event(
                self._task_id,
                TaskEventType.STEP_PROGRESS,
                status=TaskStatus.RUNNING,
                step_index=data.get("step"),
                data=data,
            )
            return
        if event_type is EventType.EXTENSION_EVENT:
            repository.append_task_event(
                self._task_id,
                TaskEventType.EXTENSION_EVENT,
                status=TaskStatus.RUNNING,
                data=data,
            )
            return
        if event_type is EventType.MODEL_USAGE:
            repository.record_model_usage(self._task_id, data)
            repository.append_task_event(
                self._task_id,
                TaskEventType.MODEL_USAGE,
                status=TaskStatus.RUNNING,
                data=data,
            )
            return
        if event_type is EventType.TOOL_STARTED:
            service.record_tool_started(self._task_id, data)
            return
        if event_type is EventType.TOOL_COMPLETED:
            service.record_tool_completion(self._task_id, data)
            return
        if event_type is EventType.APPROVAL_REQUIRED:
            return

    async def flush(self, *, check_cancelled: bool = True) -> None:
        """Persist buffered answer text without reordering surrounding events."""
        if not self._pending_answer_tokens:
            return
        text = "".join(self._pending_answer_tokens)
        count = len(self._pending_answer_tokens)
        persisted = False
        def persist(service):
            nonlocal persisted
            if check_cancelled and service._repository.is_task_cancelled(self._task_id):
                raise TaskCancelledError("task cancelled")
            service._repository.append_task_event(
                self._task_id, TaskEventType.ANSWER_TOKEN,
                status=TaskStatus.RUNNING, data={"text": text},
            )
            persisted = True
        try:
            await self._write(persist)
        finally:
            # Cancellation may arrive after the shielded write committed. Do
            # not replay that batch during cancellation cleanup.
            if persisted:
                del self._pending_answer_tokens[:count]
                self._pending_answer_chars -= len(text)
                self._last_answer_flush_at = time.monotonic()


class AssistantTaskRunner:
    """Run durable assistant tasks in the current process."""

    def __init__(self, session_factory: Callable = SessionLocal) -> None:
        self._session_factory = session_factory
        self._tasks: dict[int, asyncio.Task] = {}
        self._title_tasks: dict[int, asyncio.Task] = {}

    async def _write(self, operation):
        def run():
            with self._session_factory() as db:
                return operation(AssistantService(AssistantRepository(db)))
        # Finish the transaction before cancellation cleanup attempts another
        # write. Cancelling to_thread alone cannot stop a SQLite lock wait.
        pending = asyncio.create_task(asyncio.to_thread(run))
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            await pending
            raise

    def _schedule_title(self, conversation_id: int) -> None:
        if conversation_id in self._title_tasks:
            return
        worker = asyncio.create_task(self._generate_title(conversation_id))
        self._title_tasks[conversation_id] = worker
        worker.add_done_callback(lambda _: self._title_tasks.pop(conversation_id, None))

    async def _generate_title(self, conversation_id: int) -> None:
        db = self._session_factory()
        try:
            await asyncio.wait_for(
                AssistantService(AssistantRepository(db)).generate_conversation_title(conversation_id, persist=self._write),
                timeout=8,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            # A failed title summary must leave the completed answer intact.
            db.rollback()
            logger.info('Assistant title generation skipped: conversation_id=%s', conversation_id)
        finally:
            db.close()

    def start_message(self, task_id: int, conversation_id: int) -> None:
        self._start(
            task_id,
            self._run_message(task_id, conversation_id),
        )

    def start_resume(self, task_id: int, conversation_id: int, checkpoint, decisions: dict) -> None:
        self._start(
            task_id,
            self._run_resume(task_id, conversation_id, checkpoint, decisions),
        )

    def is_running(self, task_id: int) -> bool:
        worker = self._tasks.get(task_id)
        return worker is not None and not worker.done()

    def cancel(self, task_id: int) -> bool:
        worker = self._tasks.get(task_id)
        if worker is None or worker.done():
            return False
        worker.cancel()
        return True

    async def recover_pending(self) -> None:
        """Requeue safe queued work and fail stale in-flight work explicitly."""
        queued = await asyncio.to_thread(self._recover_pending)
        for task_id, conversation_id in queued:
            self.start_message(task_id, conversation_id)

    def _recover_pending(self):
        queued = []
        db = self._session_factory()
        try:
            repository = AssistantRepository(db)
            repository.restore_waiting_notifications()
            tasks = repository.list_tasks_for_recovery()
            for task in tasks:
                if task.status == TaskStatus.QUEUED.value:
                    queued.append((task.id, task.conversation_id))
                    continue
                repository.finish_task(
                    task.id,
                    status=TaskStatus.FAILED.value,
                    final_message_id=None,
                    error_code="worker_restarted",
                    event_data={
                        "code": "worker_restarted",
                        "message": "任务所在 worker 已重启，任务未能从安全检查点恢复。",
                    },
                )
        finally:
            db.close()

        return queued

    def _start(self, task_id: int, coroutine) -> None:
        existing = self._tasks.get(task_id)
        if existing is not None and not existing.done():
            coroutine.close()
            return
        worker = asyncio.create_task(coroutine)
        self._tasks[task_id] = worker

        def cleanup(completed: asyncio.Task) -> None:
            if self._tasks.get(task_id) is completed:
                self._tasks.pop(task_id, None)
            try:
                completed.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Assistant task worker crashed: task_id=%s", task_id)

        worker.add_done_callback(cleanup)

    async def _run_message(self, task_id: int, conversation_id: int) -> None:
        db = self._session_factory()
        service = AssistantService(AssistantRepository(db))
        sink: DurableRuntimeEventSink | None = None
        try:
            if not await self._write(lambda worker: worker._repository.claim_task(task_id)):
                return
            if service._repository.is_task_cancelled(task_id):
                return
            task_run = service._repository.get_task_run(task_id)
            context_result = await service.prepare_context(conversation_id, persist=self._write)
            if context_result is not None:
                await self._write(lambda worker: worker._repository.append_task_event(
                    task_id,
                    TaskEventType.CONTEXT_PREPARED,
                    status=TaskStatus.RUNNING,
                    data={
                        "compressed": context_result.compressed,
                        "compression_status": context_result.compression_status,
                        "mode": context_result.mode.value,
                        "usage_before": context_result.usage_before.model_dump(mode="json"),
                        "usage_after": context_result.usage_after.model_dump(mode="json"),
                        "compressed_message_count": context_result.compressed_message_count,
                    },
                ))
            client = service.build_failover_client()
            runtime = service.build_runtime(client)
            messages = (
                context_result.messages
                if context_result is not None
                else build_assistant_messages(
                    [
                        ModelMessage(role=item.role, content=item.content)
                        for item in service.get_conversation(conversation_id).messages
                    ]
                )
            )
            original = next((m.content for m in reversed(messages) if m.role == "user" and m.content.strip()), "")
            watch_request = (task_run.context or {}).get("watch_request") or inspect_watch_request(original, context=dict(task_run.context or {}))
            watch_request = service.refresh_legacy_watch_retry(task_run, watch_request)
            request = RunRequest(
                run_id=str(task_id),
                messages=messages,
                context={
                    **dict(task_run.context or {}),
                    "watch_request": watch_request,
                    **(
                        {
                            "context_usage": context_result.usage_after.model_dump(mode="json"),
                            "context_compressed": context_result.compressed,
                        }
                        if context_result is not None
                        else {}
                    ),
                },
                limits=RunLimits(
                    max_steps=ASSISTANT_MAX_STEPS,
                    max_tool_calls=ASSISTANT_MAX_TOOL_CALLS,
                    run_timeout_seconds=ASSISTANT_RUN_TIMEOUT_SECONDS,
                    tool_timeout_seconds=ASSISTANT_TOOL_TIMEOUT_SECONDS,
                ),
            )
            sink = DurableRuntimeEventSink(service, task_id, context_result, persist=self._write)
            result = await asyncio.wait_for(
                runtime.run(
                    request,
                    sink,
                ),
                timeout=ASSISTANT_RUN_TIMEOUT_SECONDS,
            )
            await sink.flush()
            await self._finish_result(
                service,
                task_id,
                conversation_id,
                result,
                composer_client=client,
                list_counts_requested=is_list_count_question(request.messages),
            )
        except TaskCancelledError:
            await self._flush_sink(sink)
            await self._write(lambda worker: self._cancel_if_needed(worker, task_id))
        except asyncio.TimeoutError:
            await self._flush_sink(sink)
            await self._write(lambda worker: self._fail(worker, task_id, "run_timeout"))
        except asyncio.CancelledError:
            await self._flush_sink(sink)
            if not service._repository.is_task_cancelled(task_id):
                await self._write(lambda worker: self._fail(worker, task_id, "worker_cancelled"))
            raise
        except Exception:
            await self._flush_sink(sink)
            logger.exception("Assistant task failed: task_id=%s", task_id)
            await self._write(lambda worker: self._fail(worker, task_id, "transport_failed"))
        finally:
            db.close()

    async def _run_resume(
        self, task_id: int, conversation_id: int, checkpoint, decisions: dict
    ) -> None:
        db = self._session_factory()
        service = AssistantService(AssistantRepository(db))
        sink: DurableRuntimeEventSink | None = None
        try:
            if not await self._write(lambda worker: worker._repository.claim_task(task_id)):
                return
            if service._repository.is_task_cancelled(task_id):
                return
            client = service.build_failover_client()
            runtime = service.build_runtime(client)
            task_run = service._repository.get_task_run(task_id)
            resume_context = {k: v for k, v in dict(task_run.context or {}).items() if k not in {"tool_choice", "allowed_tool_names"}}
            if resume_context.get("watch_request"):
                resume_context["watch_request"] = service.refresh_legacy_watch_retry(task_run, resume_context["watch_request"])
            request = RunRequest(
                run_id=str(task_id),
                messages=checkpoint.messages,
                context=resume_context,
                limits=RunLimits(
                    max_steps=ASSISTANT_MAX_STEPS,
                    max_tool_calls=ASSISTANT_MAX_TOOL_CALLS,
                    run_timeout_seconds=ASSISTANT_RUN_TIMEOUT_SECONDS,
                    tool_timeout_seconds=ASSISTANT_TOOL_TIMEOUT_SECONDS,
                ),
            )
            sink = DurableRuntimeEventSink(service, task_id, persist=self._write)
            result = await asyncio.wait_for(
                runtime.resume(
                    request,
                    checkpoint,
                    decisions,
                    sink,
                ),
                timeout=ASSISTANT_RUN_TIMEOUT_SECONDS,
            )
            await sink.flush()
            await self._finish_result(
                service,
                task_id,
                conversation_id,
                result,
                composer_client=client,
                list_counts_requested=is_list_count_question(request.messages),
            )
        except TaskCancelledError:
            await self._flush_sink(sink)
            await self._write(lambda worker: self._cancel_if_needed(worker, task_id))
        except asyncio.TimeoutError:
            await self._flush_sink(sink)
            await self._write(lambda worker: self._fail(worker, task_id, "run_timeout"))
        except asyncio.CancelledError:
            await self._flush_sink(sink)
            if not service._repository.is_task_cancelled(task_id):
                await self._write(lambda worker: self._fail(worker, task_id, "worker_cancelled"))
            raise
        except Exception:
            await self._flush_sink(sink)
            logger.exception("Assistant approval resume failed: task_id=%s", task_id)
            await self._write(lambda worker: self._fail(worker, task_id, "transport_failed"))
        finally:
            db.close()

    async def _finish_result(
        self,
        service: AssistantService,
        task_id: int,
        conversation_id: int,
        result: RunResult,
        *,
        composer_client=None,
        list_counts_requested: bool = False,
    ) -> None:
        if result.status is RunStatus.WAITING_FOR_APPROVAL:
            def pause(worker):
                approvals = worker.pause_task(task_id, result)
                for approval in approvals:
                    worker._repository.append_task_event(
                        task_id,
                        TaskEventType.APPROVAL_REQUIRED,
                        status=TaskStatus.WAITING_APPROVAL,
                        data={
                            "approval_id": approval.id,
                            "call_id": approval.call_id,
                            "name": approval.tool_name,
                            "risk": approval.risk,
                            "arguments": approval.arguments or {},
                            "presentation": approval.presentation or {},
                            "expires_at": AssistantRepository._utc_timestamp(approval.expires_at).isoformat()
                            if approval.expires_at
                            else "",
                        },
                    )
                worker._repository.append_task_event(
                    task_id,
                    TaskEventType.TASK_PAUSED,
                    status=TaskStatus.WAITING_APPROVAL,
                    data={"reason": "approval_required"},
                )
            await self._write(pause)
            return
        if result.status is not RunStatus.COMPLETED or not result.answer.strip():
            await self._write(lambda worker: self._fail(worker, task_id, result.error_code or "empty_answer"))
            return
        tokens_before = int(getattr(composer_client, "total_tokens_used", 0) or 0)
        structured_result = await build_assistant_result(
            task_id=task_id,
            answer=result.answer,
            invocations=await self._write(lambda worker: worker._repository.list_task_tool_invocations(task_id)),
            language=await self._write(lambda worker: resolve_report_language(worker._repository.session)),
            list_counts_requested=list_counts_requested,
            client=composer_client,
        )
        tokens_after = int(getattr(composer_client, "total_tokens_used", 0) or 0)
        composer_usage = getattr(composer_client, "last_usage", None)
        if tokens_after > tokens_before and composer_usage is not None:
            usage_data = (
                composer_usage.model_dump(mode="json")
                if hasattr(composer_usage, "model_dump")
                else dict(composer_usage)
            )
            usage_data["phase"] = "result_composition"
            def record_usage(worker):
                worker._repository.record_model_usage(task_id, usage_data)
                worker._repository.append_task_event(
                    task_id,
                    TaskEventType.MODEL_USAGE,
                    status=TaskStatus.RUNNING,
                    data=usage_data,
                )
            await self._write(record_usage)
        completed = await self._write(lambda worker: worker._repository.complete_task_with_message(
            task_id,
            conversation_id,
            result.answer,
            result_data=structured_result.model_dump(mode="json"),
        ))
        if completed is not None:
            self._schedule_title(conversation_id)

    def _fail(self, service: AssistantService, task_id: int, error_code: str) -> None:
        descriptor = descriptor_for_code(error_code)
        message = (
            descriptor.message
            if error_code.startswith("ai_")
            else _ERROR_MESSAGES.get(error_code, _ERROR_MESSAGES["transport_failed"])
        )
        service._repository.finish_task(
            task_id,
            status=TaskStatus.FAILED.value,
            final_message_id=None,
            error_code=error_code,
            event_data={
                "code": error_code,
                "message": message,
                "retryable": descriptor.retryable if error_code.startswith("ai_") else True,
            },
        )

    async def _flush_sink(self, sink: DurableRuntimeEventSink | None) -> None:
        if sink is None:
            return
        try:
            await sink.flush(check_cancelled=False)
        except Exception:
            logger.exception("Failed to flush assistant answer tokens: task_id=%s", sink._task_id)

    def _cancel_if_needed(self, service: AssistantService, task_id: int) -> None:
        if not service._repository.is_task_cancelled(task_id):
            service._repository.cancel_task(task_id)


assistant_task_runner = AssistantTaskRunner()
