import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from pathlib import Path
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatAction, ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from assistant import (
    AssistantError,
    KimiClient,
    SESSIONS_ROOT,
    ask,
    cited_sources,
    list_sessions,
    load_session,
    new_session,
)
from indexer import PROJECT_ROOT, build_index, start_model_preload

CONFIG = "B2"
MAX_MESSAGE = 4096
MAX_ATTEMPTS = 5
BLOCK_HOURS = 24
TYPING_INTERVAL = 4.0
MAX_TITLE = 60
RECENT_ON_OPEN = 5

ACCESS_PATH = SESSIONS_ROOT / "_access.json"
CHATS_PATH = SESSIONS_ROOT / "_chats.json"
OWNERS_PATH = SESSIONS_ROOT / "_owners.json"

COMMANDS = [
    ("start", "приветствие и авторизация"),
    ("new", "новая сессия диалога"),
    ("sessions", "список сессий, открытие кнопкой"),
    ("resume", "переключить активную сессию: /resume <id>"),
    ("history", "история активной сессии"),
    ("help", "список команд"),
]
ADMIN_COMMANDS = [("reindex", "переиндексация документации")]

GREETING = (
    "Помощник по документации проекта «онлайн-магазин обуви».\n"
    "Задайте вопрос текстом — отвечу по документации со ссылками на источники.\n\n"
    "Список команд: /help"
)
PASSWORD_PROMPT = "Это закрытый бот. Введите кодовое слово."

BOT: Bot
CLIENT: KimiClient
ACCESS: "AccessStore"
CHATS: "ChatMap"
OWNERS: "OwnersStore"
PASSWORD: str
ADMIN_IDS: set[int]
DEFAULT_DOCS_BASE_URL = "https://github.com/Flaysar/rag_agent_simulative/blob/main"
DOCS_BASE_URL: str = DEFAULT_DOCS_BASE_URL


def doc_url(file_path: str) -> str:
    """Публичная ссылка на файл документации в репозитории."""
    public_path = file_path
    if file_path.startswith("Шум_Хабр/"):
        public_path = f"Документация/{file_path}"
    return f"{DOCS_BASE_URL}/{quote(public_path, safe='/')}"


def env_value(name: str) -> str | None:
    if value := os.environ.get(name):
        return value
    env_path = PROJECT_ROOT / ".env"
    try:
        if not env_path.is_file():
            return None
        prefix = f"{name}="
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith(prefix):
                value = line.partition("=")[2].strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                return value or None
    except OSError as error:
        raise AssistantError("Не удалось прочитать .env.") from error
    return None


def parse_admin_ids(raw: str | None) -> set[int]:
    ids = set()
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part:
            try:
                ids.add(int(part))
            except ValueError:
                continue
    return ids


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AccessStore:
    """Авторизованные чаты, счётчики попыток и блокировки."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.allowed: set[int] = set()
        self.guards: dict[int, dict[str, object]] = {}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.allowed = {int(chat_id) for chat_id in data.get("allowed", [])}
            self.guards = {
                int(chat_id): guard for chat_id, guard in data.get("guards", {}).items()
            }
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            self.allowed, self.guards = set(), {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "allowed": sorted(self.allowed),
            "guards": {str(chat_id): guard for chat_id, guard in self.guards.items()},
        }
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        tmp_path.replace(self.path)

    def is_allowed(self, chat_id: int) -> bool:
        return chat_id in self.allowed

    def is_blocked(self, chat_id: int) -> bool:
        guard = self.guards.get(chat_id)
        if not guard or not guard.get("blocked_until"):
            return False
        until = datetime.fromisoformat(str(guard["blocked_until"]))
        if utcnow() < until:
            return True
        del self.guards[chat_id]
        self._save()
        return False

    def record_failure(self, chat_id: int) -> int:
        """Фиксирует неверную попытку, возвращает остаток (0 — блокировка)."""
        guard = self.guards.setdefault(chat_id, {"attempts": 0, "blocked_until": None})
        guard["attempts"] = int(guard["attempts"]) + 1
        remaining = MAX_ATTEMPTS - int(guard["attempts"])
        if remaining <= 0:
            guard["blocked_until"] = (
                utcnow() + timedelta(hours=BLOCK_HOURS)
            ).isoformat()
            remaining = 0
        self._save()
        return remaining

    def authorize(self, chat_id: int) -> None:
        self.allowed.add(chat_id)
        self.guards.pop(chat_id, None)
        self._save()


class ChatMap:
    """Маппинг chat_id -> активная сессия."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.mapping: dict[int, str] = {}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.mapping = {int(chat_id): str(sid) for chat_id, sid in data.items()}
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            self.mapping = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(
                {str(chat_id): sid for chat_id, sid in self.mapping.items()},
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        tmp_path.replace(self.path)

    def get(self, chat_id: int) -> str | None:
        return self.mapping.get(chat_id)

    def set(self, chat_id: int, session_id: str) -> None:
        self.mapping[chat_id] = session_id
        self._save()

    def items(self) -> list[tuple[int, str]]:
        return list(self.mapping.items())


class OwnersStore:
    """Владелец сессии: session_id -> chat_id."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.owners: dict[str, int] = {}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.owners = {str(sid): int(chat_id) for sid, chat_id in data.items()}
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            self.owners = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(self.owners, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        tmp_path.replace(self.path)

    def get(self, session_id: str) -> int | None:
        return self.owners.get(session_id)

    def set(self, session_id: str, chat_id: int) -> None:
        self.owners[session_id] = chat_id
        self._save()


def session_owner(session_id: str) -> int | None:
    """Владелец сессии. Наследование для сессий до введения владельцев:
    однозначный маппинг — тому чату; неоднозначный или отсутствующий —
    первому администратору как куратору дореволюционных данных."""
    owner = OWNERS.get(session_id)
    if owner is not None:
        return owner
    candidates = [chat_id for chat_id, sid in CHATS.items() if sid == session_id]
    if len(candidates) == 1:
        owner = candidates[0]
    elif ADMIN_IDS:
        owner = min(ADMIN_IDS)
    else:
        return None
    OWNERS.set(session_id, owner)
    return owner


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """Режет текст на части в пределах лимита по границам абзацев и строк."""
    parts = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind("\n\n")
        if cut < limit // 2:
            cut = window.rfind("\n")
        if cut < limit // 2:
            cut = limit
        parts.append(remaining[:cut])
        remaining = remaining[cut:] if cut == limit else remaining[cut:].lstrip("\n")
    parts.append(remaining)
    return parts


def session_title(session) -> str:
    """Название сессии — первый вопрос, урезанный до MAX_TITLE символов."""
    for message in session.messages:
        if message["role"] == "user":
            title = " ".join(str(message["content"]).split())
            if len(title) > MAX_TITLE:
                title = title[: MAX_TITLE - 1].rstrip() + "…"
            return title
    return "Новая сессия"


async def setup_commands() -> None:
    """Регистрирует меню команд; /reindex виден только администраторам."""
    user_commands = [
        BotCommand(command=command, description=description)
        for command, description in COMMANDS
    ]
    await BOT.set_my_commands(user_commands)
    admin_commands = user_commands + [
        BotCommand(command=command, description=description)
        for command, description in ADMIN_COMMANDS
    ]
    for chat_id in ADMIN_IDS:
        await BOT.set_my_commands(
            admin_commands, scope=BotCommandScopeChat(chat_id=chat_id)
        )


def help_text(chat_id: int) -> str:
    commands = list(COMMANDS)
    if chat_id in ADMIN_IDS:
        commands += ADMIN_COMMANDS
    lines = [f"/{command} — {description}" for command, description in commands]
    return "Команды:\n" + "\n".join(lines)


async def safe_send(chat_id: int, text: str, html: bool = False) -> None:
    try:
        kwargs: dict[str, object] = {}
        if html:
            kwargs["parse_mode"] = "HTML"
            kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
        await BOT.send_message(chat_id, text, **kwargs)
    except Exception as error:
        print(f"Не удалось отправить сообщение в чат {chat_id}: {error}")


async def typing_loop(chat_id: int) -> None:
    try:
        while True:
            await BOT.send_chat_action(chat_id, ChatAction.TYPING)
            await asyncio.sleep(TYPING_INTERVAL)
    except asyncio.CancelledError:
        pass


def active_session(chat_id: int):
    session_id = CHATS.get(chat_id)
    if session_id and session_owner(session_id) == chat_id:
        try:
            return load_session(session_id, SESSIONS_ROOT)
        except AssistantError:
            pass
    session = new_session(SESSIONS_ROOT)
    CHATS.set(chat_id, session.id)
    OWNERS.set(session.id, chat_id)
    return session


async def process_question(chat_id: int, question: str) -> None:
    session = await asyncio.to_thread(active_session, chat_id)
    typing = asyncio.create_task(typing_loop(chat_id))
    try:
        answer, sources = await asyncio.to_thread(ask, session, question, CLIENT, CONFIG)
    except (AssistantError, ValueError) as error:
        await safe_send(chat_id, f"Ошибка: {error}")
        return
    finally:
        typing.cancel()
    for part in split_message(answer):
        await safe_send(chat_id, part)
    cited = cited_sources(answer, sources, session.source_numbers)
    if cited:
        lines = ["Источники:"]
        for number, source in cited:
            metadata = source["metadata"]
            file = html_escape(str(metadata["file"]))
            section = html_escape(str(metadata["section_path"]))
            url = html_escape(doc_url(str(metadata["file"])), quote=True)
            lines.append(f'[{number}] <a href="{url}">{file}</a> — {section}')
        for part in split_message("\n".join(lines)):
            await safe_send(chat_id, part, html=True)


async def process_reindex(chat_id: int) -> None:
    await safe_send(chat_id, "Запускаю переиндексацию…")
    try:
        stats = await asyncio.to_thread(build_index, CONFIG)
    except (AssistantError, ValueError) as error:
        await safe_send(chat_id, f"Ошибка: {error}")
        return
    await safe_send(
        chat_id,
        f"Готово: добавлено файлов {stats['added_files']} "
        f"(чанков {stats['added_chunks']}), пропущено файлов {stats['skipped_files']}, "
        f"удалено файлов {stats['removed_files']} (чанков {stats['removed_chunks']}).",
    )


_chat_queues: dict[int, asyncio.Queue] = {}
_chat_workers: dict[int, asyncio.Task] = {}


async def enqueue(chat_id: int, kind: str, payload: str) -> None:
    queue = _chat_queues.setdefault(chat_id, asyncio.Queue())
    await queue.put((kind, payload))
    worker = _chat_workers.get(chat_id)
    if worker is None or worker.done():
        _chat_workers[chat_id] = asyncio.create_task(chat_worker(chat_id))


async def chat_worker(chat_id: int) -> None:
    queue = _chat_queues[chat_id]
    while True:
        kind, payload = await queue.get()
        try:
            if kind == "question":
                await process_question(chat_id, payload)
            elif kind == "reindex":
                await process_reindex(chat_id)
        except Exception as error:
            await safe_send(chat_id, f"Ошибка: {type(error).__name__}.")


async def try_password(message: Message) -> None:
    """Обработка сообщения от неавторизованного чата."""
    chat_id = message.chat.id
    if ACCESS.is_blocked(chat_id):
        return
    text = (message.text or "").strip()
    if text and not text.startswith("/"):
        if text == PASSWORD:
            ACCESS.authorize(chat_id)
            await message.answer(f"Доступ разрешён.\n\n{GREETING}")
            return
        remaining = ACCESS.record_failure(chat_id)
        if remaining == 0:
            await message.answer(
                "Кодовое слово неверное. Попытки исчерпаны, "
                "чат заблокирован на 24 часа."
            )
        else:
            await message.answer(
                f"Кодовое слово неверное. Осталось попыток: {remaining}."
            )
        return
    await message.answer(PASSWORD_PROMPT)


async def ensure_allowed(message: Message) -> bool:
    if ACCESS.is_allowed(message.chat.id):
        return True
    await try_password(message)
    return False


router = Router()


@router.message(F.chat.type == ChatType.PRIVATE, CommandStart())
async def cmd_start(message: Message, command: CommandObject) -> None:
    chat_id = message.chat.id
    if ACCESS.is_allowed(chat_id):
        await message.answer(GREETING)
        return
    if ACCESS.is_blocked(chat_id):
        return
    code = (command.args or "").strip()
    if code:
        if code == PASSWORD:
            ACCESS.authorize(chat_id)
            await message.answer(f"Доступ разрешён.\n\n{GREETING}")
        else:
            remaining = ACCESS.record_failure(chat_id)
            if remaining == 0:
                await message.answer(
                    "Кодовое слово неверное. Попытки исчерпаны, "
                    "чат заблокирован на 24 часа."
                )
            else:
                await message.answer(
                    f"Кодовое слово неверное. Осталось попыток: {remaining}."
                )
        return
    await message.answer(PASSWORD_PROMPT)


@router.message(F.chat.type == ChatType.PRIVATE, Command("new"))
async def cmd_new(message: Message) -> None:
    if not await ensure_allowed(message):
        return
    session = new_session(SESSIONS_ROOT)
    CHATS.set(message.chat.id, session.id)
    OWNERS.set(session.id, message.chat.id)
    await message.answer(f"Новая сессия: {session.id}")


@router.message(F.chat.type == ChatType.PRIVATE, Command("sessions"))
async def cmd_sessions(message: Message) -> None:
    if not await ensure_allowed(message):
        return
    sessions = await asyncio.to_thread(list_sessions, SESSIONS_ROOT)
    sessions = [s for s in sessions if session_owner(s.id) == message.chat.id]
    if not sessions:
        await message.answer("Сессий нет.")
        return
    active_id = CHATS.get(message.chat.id)
    lines = ["Сессии (нажмите, чтобы открыть):"]
    buttons = []
    for item in sessions:
        title = session_title(item)
        marker = " ← активная" if item.id == active_id else ""
        lines.append(f"• {title} | {item.created_at[:10]}{marker}")
        buttons.append(
            [InlineKeyboardButton(text=title, callback_data=f"resume:{item.id}")]
        )
    await message.answer(
        "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
    )


@router.callback_query(F.data.startswith("resume:"))
async def cb_resume(call: CallbackQuery) -> None:
    chat_id = call.message.chat.id
    if call.message.chat.type != ChatType.PRIVATE or not ACCESS.is_allowed(chat_id):
        await call.answer()
        return
    session_id = call.data.split(":", 1)[1]
    if session_owner(session_id) != chat_id:
        await call.answer("Сессия не найдена.", show_alert=True)
        return
    try:
        session = await asyncio.to_thread(load_session, session_id, SESSIONS_ROOT)
    except AssistantError:
        await call.answer("Сессия не найдена.", show_alert=True)
        return
    CHATS.set(chat_id, session.id)
    await call.answer("Сессия открыта")
    header = f"Сессия: {session_title(session)}\nID: {session.id}"
    recent = session.messages[-RECENT_ON_OPEN:]
    if recent:
        body = "\n\n".join(
            f"{'Вы' if item['role'] == 'user' else 'Ассистент'}: {item['content']}"
            for item in recent
        )
        text = (
            f"{header}\n\nПоследние сообщения (полная история: /history):\n\n{body}"
        )
    else:
        text = f"{header}\n\nИстория пуста."
    for part in split_message(text):
        await safe_send(chat_id, part)


@router.message(F.chat.type == ChatType.PRIVATE, Command("resume"))
async def cmd_resume(message: Message, command: CommandObject) -> None:
    if not await ensure_allowed(message):
        return
    if not command.args or not command.args.strip():
        await message.answer("Использование: /resume <id>")
        return
    session_id = command.args.strip()
    if session_owner(session_id) != message.chat.id:
        await message.answer("Сессия не найдена.")
        return
    try:
        session = load_session(session_id, SESSIONS_ROOT)
    except AssistantError:
        await message.answer("Сессия не найдена.")
        return
    CHATS.set(message.chat.id, session.id)
    await message.answer(f"Сессия восстановлена: {session.id}")


@router.message(F.chat.type == ChatType.PRIVATE, Command("history"))
async def cmd_history(message: Message) -> None:
    if not await ensure_allowed(message):
        return
    session = await asyncio.to_thread(active_session, message.chat.id)
    if not session.messages:
        await message.answer("История пуста.")
        return
    lines = []
    for item in session.messages:
        role = "Пользователь" if item["role"] == "user" else "Ассистент"
        lines.append(f"{role}: {item['content']}")
    for part in split_message("\n\n".join(lines)):
        await message.answer(part)


@router.message(F.chat.type == ChatType.PRIVATE, Command("reindex"))
async def cmd_reindex(message: Message) -> None:
    if not await ensure_allowed(message):
        return
    if message.chat.id not in ADMIN_IDS:
        await message.answer("Команда доступна только администратору.")
        return
    await enqueue(message.chat.id, "reindex", "")


@router.message(F.chat.type == ChatType.PRIVATE, Command("help"))
async def cmd_help(message: Message) -> None:
    if not await ensure_allowed(message):
        return
    await message.answer(help_text(message.chat.id))


@router.message(F.chat.type == ChatType.PRIVATE)
async def handle_message(message: Message) -> None:
    if not await ensure_allowed(message):
        return
    if not (message.text or "").strip():
        await message.answer("Поддерживаются только текстовые сообщения.")
        return
    await enqueue(message.chat.id, "question", message.text.strip())


async def on_shutdown() -> None:
    for worker in _chat_workers.values():
        worker.cancel()


async def main() -> None:
    global BOT, CLIENT, ACCESS, CHATS, PASSWORD, ADMIN_IDS, OWNERS, DOCS_BASE_URL
    token = env_value("TELEGRAM_BOT_TOKEN")
    if not token:
        raise AssistantError("Укажите TELEGRAM_BOT_TOKEN в .env или окружении.")
    PASSWORD = env_value("BOT_ACCESS_PASSWORD")
    if not PASSWORD:
        raise AssistantError("Укажите BOT_ACCESS_PASSWORD в .env или окружении.")
    ADMIN_IDS = parse_admin_ids(env_value("ADMIN_IDS"))
    DOCS_BASE_URL = env_value("DOCS_BASE_URL") or DEFAULT_DOCS_BASE_URL
    ACCESS = AccessStore(ACCESS_PATH)
    CHATS = ChatMap(CHATS_PATH)
    OWNERS = OwnersStore(OWNERS_PATH)
    CLIENT = KimiClient()
    start_model_preload()
    BOT = Bot(token=token)
    await setup_commands()
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    dispatcher.shutdown.register(on_shutdown)
    print(f"Бот запущен. Конфигурация индекса: {CONFIG}.")
    await dispatcher.start_polling(BOT)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
    except AssistantError as error:
        sys.exit(f"Ошибка: {error}")
