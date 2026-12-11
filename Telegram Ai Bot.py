import logging
import os
from collections import defaultdict, deque
from typing import Deque, Dict, List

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


def clean_secret(value: str) -> str:
    """Membersihkan spasi dan karakter tak terlihat (misalnya \\u200e) dari token/key."""
    invisible_chars = ("\u200e", "\u200f", "\u200b", "\ufeff")
    for ch in invisible_chars:
        value = value.replace(ch, "")
    return value.strip()


# ==============================================================================
# KONFIGURASI (Isi langsung di sini atau gunakan Environment Variables)
# ==============================================================================
TELEGRAM_BOT_TOKEN = clean_secret(
    os.getenv("TELEGRAM_BOT_TOKEN", "9008318118:AAFu5B64ijkv1KvfPNyVFajfXZSCy7Z1pmM")
)
AI_API_KEY = clean_secret(os.getenv("AI_API_KEY", "vk-ac89e1c4-bec3-4496-8962-1fb198dcafc4"))
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.vikey.ai").strip()
AI_CHAT_ENDPOINT = os.getenv("AI_CHAT_ENDPOINT", "/v1/chat/completions").strip()
AI_MODEL = os.getenv("AI_MODEL", "vikey/deepseek-v4.1-flash-uncensored").strip()

SYSTEM_PROMPT = "Kamu adalah asisten AI yang ramah, jelas, dan membantu."
MAX_HISTORY = 10  # Jumlah pasang pesan (user + assistant) yang disimpan per chat
REQUEST_TIMEOUT = 60.0  # Detik
TELEGRAM_MAX_MESSAGE_LEN = 4096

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


async def ask_ai(chat_id: int, user_message: str) -> str:
    """Mengirim pesan dan riwayat chat ke endpoint Vikey AI."""
    history = chat_histories[chat_id]
    messages: List[Dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(history)
    messages.append({"role": "user", "content": user_message})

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

    # Simpan ke riwayat chat hanya jika request berhasil
    history.append({"role": "user", "content": user_message})
    history.append({"role": "assistant", "content": reply_text})
    return reply_text


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler untuk perintah /start."""
    if not update.message:
        return
    await update.message.reply_text(
        "Halo! Bot AI sudah aktif.\n"
        "Kirim pesan apa saja untuk mulai mengobrol, atau gunakan /reset untuk "
        "menghapus riwayat percakapan."
    )


async def reset_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler untuk perintah /reset guna menghapus memori percakapan."""
    if not update.effective_chat or not update.message:
        return
    chat_histories.pop(update.effective_chat.id, None)
    await update.message.reply_text("Riwayat percakapan sudah direset.")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler utama untuk semua pesan teks non-perintah."""
    if not update.message or not update.message.text or not update.effective_chat:
        return

    chat_id = update.effective_chat.id
    user_text = update.message.text.strip()
    if not user_text:
        return

    # Tampilkan status "sedang mengetik..." di Telegram
    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    try:
        ai_reply = await ask_ai(chat_id, user_text)
        for chunk in split_message(ai_reply):
            await update.message.reply_text(chunk)
    except httpx.HTTPStatusError as exc:
        logger.error("HTTP error dari AI API (%s): %s", exc.response.status_code, exc.response.text)
        await update.message.reply_text(
            f"Maaf, API AI mengembalikan error ({exc.response.status_code}). "
            "Cek kembali API key, base URL, atau endpoint."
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


def main() -> None:
    if TELEGRAM_BOT_TOKEN.startswith("ISI_"):
        raise RuntimeError("Silakan isi TELEGRAM_BOT_TOKEN terlebih dahulu.")
    if AI_API_KEY.startswith("ISI_"):
        raise RuntimeError("Silakan isi AI_API_KEY terlebih dahulu.")

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("reset", reset_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("Bot Telegram AI berjalan (polling)...")
    app.run_polling()


if __name__ == "__main__":
    main()