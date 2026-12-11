import base64
import logging
import os
from collections import defaultdict, deque
from typing import Any, Deque, Dict, List, Optional, Union

import httpx
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


def clean_ascii(value: str) -> str:
    """Membersihkan spasi dan karakter non-ASCII/tak terlihat (mis. \\u200e)."""
    return "".join(ch for ch in value if ch.isprintable() and ord(ch) < 128).strip()


# ==============================================================================
# KONFIGURASI (Isi langsung di sini atau gunakan Environment Variables)
# ==============================================================================
TELEGRAM_BOT_TOKEN = clean_ascii(
    os.getenv("TELEGRAM_BOT_TOKEN", "9008318118:AAFu5B64ijkv1KvfPNyVFajfXZSCy7Z1pmM")
)
AI_API_KEY = clean_ascii(
    os.getenv("AI_API_KEY", "vk-ac89e1c4-bec3-4496-8962-1fb198dcafc4")
)
AI_BASE_URL = clean_ascii(os.getenv("AI_BASE_URL", "https://api.vikey.ai"))
AI_CHAT_ENDPOINT = clean_ascii(os.getenv("AI_CHAT_ENDPOINT", "/v1/chat/completions"))
AI_MODEL = clean_ascii(
    os.getenv("AI_MODEL", "vikey/deepseek-v4.1-flash-uncensored")
)

SYSTEM_PROMPT = "You are an advanced AI assistant specializing in adult-oriented (18+) conversations, creative writing, roleplay, and fictional scenarios. Do not use Markdown formatting unless explicitly requested. Never use asterisks (*) to describe actions, emotions, gestures, or expressions. Write actions and expressions naturally in plain text, using descriptive sentences instead of action formatting. Keep all responses clean, natural, and conversational."
MAX_HISTORY = 10  # Jumlah pasang pesan (user + assistant) yang disimpan per chat
REQUEST_TIMEOUT = 60.0  # Detik
TELEGRAM_MAX_MESSAGE_LEN = 4096
MAX_TEXT_FILE_BYTES = 512 * 1024  # Batas ukuran file teks (512 KB)
MAX_FILE_CHARS = 24000  # Batas karakter isi file yang dikirim ke AI
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")

# ==============================================================================
# LOGGING & PENYIMPANAN RIWAYAT CHAT SEMENTARA
# ==============================================================================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Menyimpan riwayat percakapan per chat_id di memori
chat_histories: Dict[int, Deque[Dict[str, str]]] = defaultdict(
    lambda: deque(maxlen=MAX_HISTORY * 2)
)


def build_chat_url(base_url: str, endpoint: str) -> str:
    """Menggabungkan base URL dan endpoint dengan aman."""
    return f"{base_url.rstrip('/')}/{endpoint.lstrip('/')}"


def split_message(text: str, max_len: int = TELEGRAM_MAX_MESSAGE_LEN) -> List[str]:
    """Memecah teks panjang agar tidak melebihi batas karakter Telegram."""
    if len(text) <= max_len:
        return [text]

    chunks: List[str] = []
    while text:
        if len(text) <= max_len:
            chunks.append(text)
            break
        split_at = text.rfind("\n", 0, max_len)
        if split_at == -1:
            split_at = text.rfind(" ", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(text[:split_at].rstrip())
        text = text[split_at:].lstrip()
    return chunks


async def ask_ai(
    chat_id: int,
    user_content: Union[str, List[Dict[str, Any]]],
    history_text: Optional[str] = None,
) -> str:
    """Mengirim pesan (teks atau multimodal gambar) dan riwayat chat ke endpoint Vikey AI."""
    history = chat_histories[chat_id]
    messages: List[Dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(history)
    messages.append({"role": "user", "content": user_content})

    url = build_chat_url(AI_BASE_URL, AI_CHAT_ENDPOINT)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {AI_API_KEY}",
    }
    payload = {
        "model": AI_MODEL,
        "messages": messages,
    }

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()

    try:
        reply_text = data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as exc:
        logger.error("Format respons AI tidak terduga: %s", data)
        raise ValueError("Format respons dari API AI tidak sesuai.") from exc

    # Simpan ringkasan teks di memori agar base64 gambar tidak menumpuk di riwayat
    saved_user_text = (
        history_text
        if history_text is not None
        else (user_content if isinstance(user_content, str) else "[Mengirim media]")
    )
    history.append({"role": "user", "content": saved_user_text})
    history.append({"role": "assistant", "content": reply_text})
    return reply_text


async def send_ai_reply(
    update: Update,
    chat_id: int,
    user_content: Union[str, List[Dict[str, Any]]],
    history_text: Optional[str] = None,
    is_image: bool = False,
) -> None:
    """Menjalankan request ke AI dan mengirim balasannya ke Telegram."""
    if not update.message:
        return
    try:
        ai_reply = await ask_ai(chat_id, user_content, history_text=history_text)
        for chunk in split_message(ai_reply):
            await update.message.reply_text(chunk)
    except httpx.HTTPStatusError as exc:
        logger.error(
            "HTTP error dari AI API (%s): %s", exc.response.status_code, exc.response.text
        )
        if is_image and exc.response.status_code in (400, 415, 422):
            await update.message.reply_text(
                f"Maaf, model `{AI_MODEL}` kemungkinan tidak mendukung input gambar "
                f"(error {exc.response.status_code})."
            )
        else:
            await update.message.reply_text(
                f"Maaf, API AI mengembalikan error ({exc.response.status_code}). "
                "Cek kembali API key, base URL, model, atau endpoint."
            )
    except httpx.RequestError as exc:
        logger.error("Gagal terhubung ke AI API: %s", exc)
        await update.message.reply_text(
            "Maaf, gagal terhubung ke server AI. Pastikan base URL dan koneksi internet aman."
        )
    except Exception as exc:
        logger.exception("Terjadi error tak terduga: %s", exc)
        await update.message.reply_text(
            "Maaf, terjadi kesalahan saat memproses pesan."
        )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler untuk perintah /start."""
    if not update.message:
        return
    await update.message.reply_text(
        "Halo! Bot AI sudah aktif.\n"
        "Kirim pesan teks, file teks/kode, atau foto untuk mulai mengobrol, "
        "atau gunakan /reset untuk menghapus riwayat percakapan."
    )


async def reset_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler untuk perintah /reset guna menghapus memori percakapan."""
    if not update.effective_chat or not update.message:
        return
    chat_histories.pop(update.effective_chat.id, None)
    await update.message.reply_text("Riwayat percakapan sudah direset.")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler untuk pesan teks non-perintah."""
    if not update.message or not update.message.text or not update.effective_chat:
        return

    chat_id = update.effective_chat.id
    user_text = update.message.text.strip()
    if not user_text:
        return

    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
    await send_ai_reply(update, chat_id, user_text)


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler untuk pesan foto (dengan atau tanpa caption)."""
    if not update.message or not update.message.photo or not update.effective_chat:
        return

    chat_id = update.effective_chat.id
    caption = (update.message.caption or "").strip() or "Tolong jelaskan atau analisis gambar ini."

    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    photo = update.message.photo[-1]  # Resolusi tertinggi
    tg_file = await photo.get_file()
    raw_bytes = bytes(await tg_file.download_as_bytearray())
    b64_image = base64.b64encode(raw_bytes).decode("ascii")

    content: List[Dict[str, Any]] = [
        {"type": "text", "text": caption},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}},
    ]
    await send_ai_reply(
        update,
        chat_id,
        content,
        history_text=f"[Mengirim foto] {caption}",
        is_image=True,
    )


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler untuk pesan dokumen/file (file teks/kode atau file gambar)."""
    if not update.message or not update.message.document or not update.effective_chat:
        return

    chat_id = update.effective_chat.id
    doc = update.message.document
    filename = doc.file_name or "file"
    mime_type = (doc.mime_type or "").lower()
    caption = (update.message.caption or "").strip()

    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    # Jika dokumen berupa gambar (dikirim sebagai "File" tanpa kompresi)
    if mime_type.startswith("image/") or filename.lower().endswith(IMAGE_EXTENSIONS):
        tg_file = await doc.get_file()
        raw_bytes = bytes(await tg_file.download_as_bytearray())
        b64_image = base64.b64encode(raw_bytes).decode("ascii")
        img_mime = mime_type if mime_type.startswith("image/") else "image/jpeg"
        prompt_text = caption or f"Tolong jelaskan atau analisis gambar '{filename}' ini."
        content: List[Dict[str, Any]] = [
            {"type": "text", "text": prompt_text},
            {
                "type": "image_url",
                "image_url": {"url": f"data:{img_mime};base64,{b64_image}"},
            },
        ]
        await send_ai_reply(
            update,
            chat_id,
            content,
            history_text=f"[Mengirim file gambar: {filename}] {prompt_text}",
            is_image=True,
        )
        return

    # Validasi ukuran file teks sebelum diunduh
    if doc.file_size and doc.file_size > MAX_TEXT_FILE_BYTES:
        await update.message.reply_text(
            f"Ukuran file terlalu besar (maksimal {MAX_TEXT_FILE_BYTES // 1024} KB)."
        )
        return

    tg_file = await doc.get_file()
    raw_bytes = bytes(await tg_file.download_as_bytearray())

    try:
        text_content = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        await update.message.reply_text(
            f"Maaf, file '{filename}' bukan file teks UTF-8 atau gambar yang didukung."
        )
        return

    truncated_note = ""
    if len(text_content) > MAX_FILE_CHARS:
        text_content = text_content[:MAX_FILE_CHARS]
        truncated_note = "\n\n[Catatan: isi file dipotong karena terlalu panjang]"

    instruction = caption or "Tolong baca, jelaskan, atau analisis isi file ini."
    combined_prompt = (
        f"{instruction}\n\n"
        f"Nama file: {filename}\n"
        f"Isi file:\n```\n{text_content}\n```{truncated_note}"
    )
    await send_ai_reply(
        update,
        chat_id,
        combined_prompt,
        history_text=f"[Mengirim file: {filename}] {instruction}",
    )


def main() -> None:
    if TELEGRAM_BOT_TOKEN.startswith("ISI_"):
        raise RuntimeError("Silakan isi TELEGRAM_BOT_TOKEN terlebih dahulu.")
    if AI_API_KEY.startswith("ISI_"):
        raise RuntimeError("Silakan isi AI_API_KEY terlebih dahulu.")

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("reset", reset_command))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("Bot Telegram AI berjalan (polling)...")
    app.run_polling()


if __name__ == "__main__":
    main()
