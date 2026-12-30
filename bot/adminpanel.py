from contextvars import ContextVar

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import SendMediaGroup, SendMessage, SendPhoto
from aiogram.types import Message

from bot import control, userbot

current_admin: ContextVar[int | None] = ContextVar("current_admin", default=None)


class TrackReplies(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        response = await make_request(bot, method)
        uid = current_admin.get()
        if uid is not None and isinstance(method, (SendMessage, SendPhoto, SendMediaGroup)) and method.chat_id == uid:
            sent = response if isinstance(response, list) else [response]
            userbot.remember(uid, *[m.message_id for m in sent if isinstance(m, Message)])
        return response


async def admin_scope(handler, event, data):
    user, chat = data.get("event_from_user"), data.get("event_chat")
    if not user or not chat or chat.type != "private" or not control.is_admin(user.id):
        return await handler(event, data)
    token = current_admin.set(user.id)
    try:
        if event.message:
            userbot.remember(user.id, event.message.message_id)
        return await handler(event, data)
    finally:
        current_admin.reset(token)


