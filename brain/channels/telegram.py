"""Telegram channel adapter for gateway runtime."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from brain.channels.capture import (
    extract_capture_payload,
    forward_to_inbound,
    is_capture_message,
)
from brain.gateway.envelope import MessageEnvelope
from brain.gateway.gateway import GatewayReply
from brain.gateway.inbound_dedupe import IdempotencyConflictError


@dataclass
class TelegramChannelAdapter:
    token: str
    _app: object | None = field(default=None, init=False, repr=False)
    _on_message: Callable[[MessageEnvelope], Awaitable[GatewayReply]] | None = field(
        default=None,
        init=False,
        repr=False,
    )
    name: str = "telegram"

    async def start(
        self,
        on_message: Callable[[MessageEnvelope], Awaitable[GatewayReply]],
    ) -> None:  # pragma: no cover - network-bound adapter path
        self._on_message = on_message
        try:
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
            from telegram.ext import (
                Application,
                CallbackQueryHandler,
                ContextTypes,
                MessageHandler,
                filters,
            )
        except Exception as exc:
            raise RuntimeError("python-telegram-bot is required for telegram adapter.") from exc

        async def _handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            _ = context
            message = update.effective_message
            user = update.effective_user
            if message is None or user is None or self._on_message is None:
                return
            text = message.text or ""
            if not text.strip():
                return

            # ── #capture shortcut: forward to /inbound/ingest, skip gateway ──
            if is_capture_message(text):
                payload = extract_capture_payload(
                    text,
                    source="telegram",
                    chat_id=str(message.chat_id),
                    message_id=str(message.message_id),
                )
                try:
                    result = await asyncio.to_thread(forward_to_inbound, payload)
                except Exception as exc:  # pragma: no cover - network path
                    await message.reply_text(f"capture failed: {exc}")
                    return
                if result.get("ok"):
                    chunks = (result.get("data") or {}).get("chunks_added")
                    suffix = f" ({chunks} chunks)" if chunks else ""
                    await message.reply_text(f"captured{suffix}")
                else:
                    await message.reply_text(
                        f"capture failed: {result.get('message') or 'unknown'}"
                    )
                return

            envelope = MessageEnvelope.create(
                channel="telegram",
                peer_id=str(user.id),
                thread_id=str(message.message_thread_id) if message.message_thread_id else None,
                text=text,
                metadata={
                    "username": user.username,
                    "chat_id": str(message.chat_id),
                    "message_id": str(message.message_id),
                    "idempotency_key": f"tg:{message.chat_id}:{message.message_id}",
                },
            )
            try:
                reply = await self._on_message(envelope)
            except IdempotencyConflictError:
                await message.reply_text(
                    "Duplicate request key was reused with a different payload."
                )
                return
            if reply.approval_request_id:
                keyboard = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                "Approve", callback_data=f"sbap:{reply.approval_request_id}"
                            ),
                            InlineKeyboardButton(
                                "Deny", callback_data=f"sbad:{reply.approval_request_id}"
                            ),
                        ]
                    ]
                )
                await message.reply_text(reply.text, reply_markup=keyboard)
                return
            await message.reply_text(reply.text)

        async def _handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            _ = context
            query = update.callback_query
            user = update.effective_user
            if query is None or user is None or self._on_message is None:
                return
            data = str(query.data or "").strip()
            approve = data.startswith("sbap:")
            deny = data.startswith("sbad:")
            if not approve and not deny:
                return
            request_id = data.split(":", 1)[1].strip() if ":" in data else ""
            if not request_id:
                await query.answer("Invalid approval request id.", show_alert=True)
                return
            action = "approve" if approve else "deny"
            source_message = query.message
            envelope = MessageEnvelope.create(
                channel="telegram",
                peer_id=str(user.id),
                thread_id=str(source_message.message_thread_id)
                if source_message is not None and source_message.message_thread_id
                else None,
                text=f"/{action} {request_id}",
                metadata={
                    "username": user.username,
                    "chat_id": str(source_message.chat_id) if source_message is not None else "",
                    "callback_query_id": str(query.id),
                },
            )
            try:
                reply = await self._on_message(envelope)
            except Exception:
                await query.answer("Approval failed.", show_alert=True)
                raise
            await query.answer("Approval recorded.")
            if source_message is not None:
                await source_message.reply_text(reply.text)

        app = Application.builder().token(self.token).build()
        app.add_handler(MessageHandler(filters.TEXT, _handle_message))
        app.add_handler(CallbackQueryHandler(_handle_callback))
        self._app = app
        await app.initialize()
        await app.start()
        await app.updater.start_polling()  # type: ignore[union-attr]
        try:
            while True:
                await asyncio.sleep(3600)
        finally:
            await app.updater.stop()  # type: ignore[union-attr]
            await app.stop()
            await app.shutdown()

    async def send(
        self,
        peer_id: str,
        text: str,
        thread_id: str | None = None,
        **kwargs,
    ) -> None:  # pragma: no cover - network-bound adapter path
        _ = kwargs
        if self._app is None:
            raise RuntimeError("Telegram adapter is not started.")
        bot = getattr(self._app, "bot", None)
        if bot is None:
            raise RuntimeError("Telegram bot handle is unavailable.")
        await bot.send_message(
            chat_id=int(peer_id),
            text=text,
            message_thread_id=int(thread_id) if thread_id else None,
        )
