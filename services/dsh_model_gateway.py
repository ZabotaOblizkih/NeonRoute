"""
Локальный loopback-шлюз модели для агентного рантайма DSH.

Шлюз не содержит логики агента: он принимает OpenAI-compatible запрос,
передаёт его в низкоуровневый streaming-путь LMStudioClient и возвращает
исходные SSE-чанки без трансформации tool_calls.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional, Set

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from services.lm_studio import LMStudioClient


logger = logging.getLogger("NeonRoute.DshModelGateway")

_LOOPBACK_HOST = "127.0.0.1"

# Поля, которыми владеет оркестрация NeonRoute. Они не принимаются от DSH.
_NEONROUTE_OWNED_FIELDS = {
    "model",
    "messages",
    "stream",
    "stream_options",
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "max_tokens",
    "max_completion_tokens",
    "repeat_penalty",
    "repetition_penalty",
    "presence_penalty",
    "frequency_penalty",
    "dry_multiplier",
    "dry_base",
    "dry_allowed_length",
    "dry_penalty_last_n",
    "xtc_probability",
    "xtc_threshold",
    "chat_template_kwargs",
    "cache_prompt",
    "id_slot",
    "reasoning_effort",
    "thinking",
    "thinking_budget",
    "stop",
    "seed",
}

_TOOL_FIELDS = {"tools", "tool_choice"}


def _extract_gateway_delta_parts(chunk: Any) -> list[tuple[str, str]]:
    """Вернуть текстовые/мыслительные дельты OpenAI-совместимого SSE-чанка."""
    if not isinstance(chunk, dict):
        return []
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return []
    first = choices[0]
    if not isinstance(first, dict):
        return []
    delta = first.get("delta")
    if not isinstance(delta, dict):
        return []

    parts: list[tuple[str, str]] = []
    reasoning = delta.get("reasoning_content")
    if not isinstance(reasoning, str) or not reasoning:
        reasoning = delta.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        parts.append(("reasoning-delta", reasoning))
    content = delta.get("content")
    if isinstance(content, str) and content:
        parts.append(("text-delta", content))
    return parts


def _default_prepare_task() -> None:
    """Штатная проверка GPU/Forge перед обращением к LLM."""
    from services.vram_arbiter import VRAMArbiter

    VRAMArbiter.get_instance().prepare_for_task(
        "llm",
        {"is_ephemeral_doc": True, "mode": "engineer"},
    )


class DshModelGateway:
    """Loopback HTTP/SSE-шлюз между DSH и LMStudioClient."""

    def __init__(
        self,
        lm_client: LMStudioClient,
        *,
        token: Optional[str] = None,
        port: int = 0,
        mode: str = "engineer",
        gpu_ratio: str = "1.0",
        prepare_task: Optional[Callable[[], None]] = None,
        model: Optional[str] = None,
        enable_thinking: Optional[bool] = None,
        sampling_params: Optional[Dict[str, Any]] = None,
        on_call_metrics: Optional[Callable[[Dict[str, Any]], None]] = None,
        delta_callback: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self._lm_client = lm_client
        self._mode = mode
        self._gpu_ratio = gpu_ratio
        self._token = (token or "").strip() or secrets.token_urlsafe(32)
        self._requested_port = int(port)
        self._prepare_task = prepare_task if prepare_task is not None else _default_prepare_task
        self._generation_lock = threading.Lock()
        self._model = str(model or "").strip() or None
        self._enable_thinking = enable_thinking
        self._sampling_params = dict(sampling_params) if isinstance(sampling_params, dict) else None
        self._on_call_metrics = on_call_metrics
        self._delta_callback = delta_callback if callable(delta_callback) else None
        self._delta_callback_lock = threading.Lock()
        self._active_streams_cond = threading.Condition()
        self._active_streams = 0

        self._app = self._build_app()
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None
        self._port: Optional[int] = None
        self._start_error: Optional[str] = None
        self._start_lock = threading.Lock()
        self._active_aborts_lock = threading.Lock()
        self._active_aborts: Set[threading.Event] = set()

    def set_delta_callback(
        self,
        callback: Optional[Callable[[str, str], None]],
    ) -> None:
        """Потокобезопасно заменить получателя живых text/reasoning-дельт."""
        with self._delta_callback_lock:
            self._delta_callback = callback if callable(callback) else None

    def _notify_delta_parts(self, chunk: Any) -> None:
        with self._delta_callback_lock:
            callback = self._delta_callback
        if callback is None:
            return
        for chunk_type, text in _extract_gateway_delta_parts(chunk):
            try:
                callback(chunk_type, text)
            except Exception:
                logger.debug(
                    "[DSH-Gateway] Ошибка delta_callback для %s",
                    chunk_type,
                    exc_info=True,
                )

    @property
    def token(self) -> str:
        return self._token

    @property
    def port(self) -> Optional[int]:
        return self._port

    @property
    def base_url(self) -> str:
        if self._port is None:
            raise RuntimeError("DSH model gateway ещё не запущен.")
        return f"http://{_LOOPBACK_HOST}:{self._port}/v1"

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def configure_generation(
        self,
        *,
        model: Optional[str],
        enable_thinking: Optional[bool],
        sampling_params: Optional[Dict[str, Any]],
    ) -> None:
        """Обновляет параметры генерации, которыми владеет NeonRoute."""
        with self._generation_lock:
            self._model = str(model or "").strip() or None
            self._enable_thinking = enable_thinking
            self._sampling_params = (
                dict(sampling_params) if isinstance(sampling_params, dict) else None
            )

    def _snapshot_generation(self) -> tuple[Optional[str], Optional[bool], Optional[Dict[str, Any]]]:
        with self._generation_lock:
            sampling = dict(self._sampling_params) if self._sampling_params else None
            return self._model, self._enable_thinking, sampling

    def _build_app(self) -> FastAPI:
        app = FastAPI(
            title="NeonRoute DSH Model Gateway",
            version="1.0.0",
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
        )

        @app.post("/v1/chat/completions")
        async def chat_completions(request: Request):
            if not self._is_authorized(request):
                return JSONResponse(
                    status_code=401,
                    content={"error": {"message": "Unauthorized", "type": "authentication_error"}},
                )

            try:
                body = await request.json()
            except Exception:
                return JSONResponse(
                    status_code=400,
                    content={"error": {"message": "Invalid JSON body", "type": "invalid_request_error"}},
                )

            if not isinstance(body, dict):
                return JSONResponse(
                    status_code=400,
                    content={"error": {"message": "JSON body must be an object", "type": "invalid_request_error"}},
                )
            if body.get("stream") is not True:
                return JSONResponse(
                    status_code=400,
                    content={"error": {"message": "Only stream=true is supported", "type": "invalid_request_error"}},
                )

            messages = body.get("messages")
            if not isinstance(messages, list):
                return JSONResponse(
                    status_code=400,
                    content={"error": {"message": "messages must be an array", "type": "invalid_request_error"}},
                )

            tools = body.get("tools")
            if tools is not None and not isinstance(tools, list):
                return JSONResponse(
                    status_code=400,
                    content={"error": {"message": "tools must be an array", "type": "invalid_request_error"}},
                )

            tool_choice = body.get("tool_choice")
            extra_payload = {
                key: value
                for key, value in body.items()
                if key not in _NEONROUTE_OWNED_FIELDS and key not in _TOOL_FIELDS
            }

            abort_event = threading.Event()
            with self._active_aborts_lock:
                self._active_aborts.add(abort_event)

            return StreamingResponse(
                self._event_stream(
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    extra_payload=extra_payload,
                    abort_event=abort_event,
                ),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-store",
                    "X-Accel-Buffering": "no",
                },
            )

        return app

    def _is_authorized(self, request: Request) -> bool:
        header = request.headers.get("authorization", "")
        scheme, separator, candidate = header.partition(" ")
        if not separator or scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(candidate.strip(), self._token)

    async def _event_stream(
        self,
        *,
        messages: list,
        tools: Optional[list],
        tool_choice: Any,
        extra_payload: Dict[str, Any],
        abort_event: threading.Event,
    ):
        loop = asyncio.get_running_loop()
        queue: "asyncio.Queue[tuple[str, Any]]" = asyncio.Queue()

        def _put(kind: str, value: Any = None) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, (kind, value))
            except RuntimeError:
                # Event loop уже закрыт: поток-продюсер должен просто завершиться.
                pass

        def _producer() -> None:
            try:
                self._prepare_task()
                model, enable_thinking, sampling_params = self._snapshot_generation()
                context_length = None
                if isinstance(sampling_params, dict):
                    raw_ctx = sampling_params.get("context_length")
                    if raw_ctx is None:
                        raw_ctx = sampling_params.get("configured_limit")
                    if raw_ctx is not None:
                        try:
                            context_length = int(raw_ctx)
                        except (TypeError, ValueError):
                            context_length = None
                upstream = self._lm_client.stream_agent_completion(
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    model=model,
                    context_length=context_length,
                    gpu_ratio=self._gpu_ratio,
                    mode=self._mode,
                    enable_thinking=enable_thinking,
                    sampling_params=sampling_params,
                    extra_payload=extra_payload,
                    abort_event=abort_event,
                    purpose="dsh-agent",
                    on_call_metrics=self._on_call_metrics,
                )
                try:
                    for chunk in upstream:
                        if abort_event.is_set():
                            break
                        self._notify_delta_parts(chunk)
                        _put("chunk", chunk)
                finally:
                    close_upstream = getattr(upstream, "close", None)
                    if callable(close_upstream):
                        try:
                            close_upstream()
                        except Exception:
                            pass
                _put("cancelled" if abort_event.is_set() else "done")
            except InterruptedError:
                _put("cancelled")
            except Exception as exc:
                logger.error(f"[DSH-Gateway] Ошибка upstream-потока: {exc}")
                _put("error", str(exc))
            finally:
                with self._active_streams_cond:
                    self._active_streams -= 1
                    self._active_streams_cond.notify_all()

        with self._active_streams_cond:
            self._active_streams += 1
        thread = threading.Thread(
            target=_producer,
            name="DSHModelGatewayStream",
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            with self._active_streams_cond:
                self._active_streams -= 1
                self._active_streams_cond.notify_all()
            raise

        try:
            while True:
                kind, value = await queue.get()
                if kind == "chunk":
                    yield self._sse_json(value)
                elif kind == "error":
                    yield self._sse_json(
                        {"error": {"message": str(value), "type": "upstream_error"}}
                    )
                    yield b"data: [DONE]\n\n"
                    break
                else:
                    yield b"data: [DONE]\n\n"
                    break
        except asyncio.CancelledError:
            abort_event.set()
            raise
        finally:
            abort_event.set()
            with self._active_aborts_lock:
                self._active_aborts.discard(abort_event)

    @staticmethod
    def _sse_json(payload: Any) -> bytes:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return f"data: {encoded}\n\n".encode("utf-8")

    @staticmethod
    def _pick_free_loopback_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((_LOOPBACK_HOST, 0))
            return int(sock.getsockname()[1])

    def wait_for_idle(self, timeout: float = 5.0) -> bool:
        """Wait until every active upstream producer has finished its finally block."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._active_streams_cond:
            while self._active_streams > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._active_streams_cond.wait(timeout=remaining)
            return True

    def start(self, timeout: float = 10.0) -> str:
        """Запускает шлюз в фоновом потоке и возвращает его base URL."""
        with self._start_lock:
            if self.is_running:
                return self.base_url

            if self._requested_port:
                port = self._requested_port
            else:
                port = self._pick_free_loopback_port()

            self._start_error = None
            config = uvicorn.Config(
                self._app,
                host=_LOOPBACK_HOST,
                port=port,
                log_config=None,
                access_log=False,
            )
            server = uvicorn.Server(config)
            server.install_signal_handlers = lambda: None

            def _runner() -> None:
                try:
                    server.run()
                except Exception as exc:
                    self._start_error = str(exc)
                    logger.error(f"[DSH-Gateway] Ошибка потока сервера: {exc}", exc_info=True)

            thread = threading.Thread(
                target=_runner,
                name="NeonRouteDshModelGateway",
                daemon=True,
            )
            self._server = server
            self._thread = thread
            self._port = port
            thread.start()

        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            if self._start_error:
                self.stop()
                raise RuntimeError(f"Не удалось запустить DSH model gateway: {self._start_error}")
            if getattr(server, "started", False):
                logger.info(f"[DSH-Gateway] Запущен на {_LOOPBACK_HOST}:{port}")
                return self.base_url
            if not thread.is_alive():
                self.stop()
                raise RuntimeError("Поток DSH model gateway завершился при старте.")
            time.sleep(0.02)

        self.stop()
        raise RuntimeError("Не удалось дождаться старта DSH model gateway.")

    def stop(self, timeout: float = 5.0) -> None:
        """Останавливает шлюз и отменяет все активные upstream-потоки."""
        with self._active_aborts_lock:
            aborts = list(self._active_aborts)
        for event in aborts:
            event.set()

        server = self._server
        thread = self._thread
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

        with self._start_lock:
            self._server = None
            self._thread = None
            self._port = None

    def __enter__(self) -> "DshModelGateway":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


__all__ = ["DshModelGateway"]
