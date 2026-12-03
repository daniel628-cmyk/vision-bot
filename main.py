import os
import io
import json
import time
import sqlite3
import traceback
import urllib.parse
import urllib.request

import telebot
from telebot import types
import pytesseract
from PIL import Image
from deep_translator import GoogleTranslator, MyMemoryTranslator

# --- Tesseract Configuration ---
pytesseract.pytesseract.tesseract_cmd = '/usr/bin/tesseract'

TOKEN = os.environ.get('BOT_TOKEN')
if not TOKEN:
    raise RuntimeError('BOT_TOKEN environment variable is missing. Set it in your hosting dashboard.')

bot = telebot.TeleBot(TOKEN)

# Admin user ID for /stats and /broadcast
ADMIN_ID = 5544893200

# Required Channel Configuration
REQUIRED_CHANNEL = "@ethio_vision_tools"
REQUIRED_CHANNEL_URL = "https://t.me/ethio_vision_tools"

# --- Database Setup ---
conn = sqlite3.connect('users.db', check_same_thread=False)
cursor = conn.cursor()
cursor.execute('CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY)')
conn.commit()


def add_user(user_id):
    cursor.execute('INSERT OR IGNORE INTO users (user_id) VALUES (?)', (user_id,))
    conn.commit()


def get_all_users():
    cursor.execute('SELECT user_id FROM users')
    return [row[0] for row in cursor.fetchall()]


def is_channel_member(user_id):
    """Check whether user_id is a member/admin/creator of REQUIRED_CHANNEL."""
    try:
        member = bot.get_chat_member(REQUIRED_CHANNEL, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception as e:
        print(f"[CHANNEL CHECK ERROR] user_id={user_id}: {e}")
        return False


def send_join_prompt(chat_id, reply_to_message_id=None):
    """Send channel join prompt with Join and Check Join buttons."""
    join_text = (
        "⚠️ ቦቱን ለመጠቀም መጀመሪያ የእኛን ቻናል ይቀላቀሉ!\n\n"
        f"📢 ቻናል: {REQUIRED_CHANNEL}\n\n"
        "1️⃣ ከታች ያለውን **Join Channel** በተን ተጭነው ቻናሉን ይቀላቀሉ።\n"
        "2️⃣ ከዚያ **✅ የተቀላቀልኩት (Check)** የሚለውን ይጫኑ።"
    )
    markup = types.InlineKeyboardMarkup(row_width=1)
    btn_join = types.InlineKeyboardButton("📢 Join Channel", url=REQUIRED_CHANNEL_URL)
    btn_check = types.InlineKeyboardButton("✅ የተቀላቀልኩት (Check)", callback_data="check_join")
    markup.add(btn_join, btn_check)
    bot.send_message(
        chat_id,
        join_text,
        reply_markup=markup,
        reply_to_message_id=reply_to_message_id,
    )


def ensure_joined(message_or_call):
    """Return True if user joined REQUIRED_CHANNEL, otherwise send join prompt and return False."""
    if isinstance(message_or_call, types.CallbackQuery):
        user_id = message_or_call.from_user.id
        chat_id = message_or_call.message.chat.id
        if is_channel_member(user_id):
            add_user(user_id)
            return True
        try:
            bot.answer_callback_query(
                message_or_call.id,
                "⚠️ መጀመሪያ ቻናሉን ይቀላቀሉ!",
                show_alert=True,
            )
        except Exception:
            pass
        send_join_prompt(chat_id)
        return False
    else:
        user_id = message_or_call.from_user.id
        chat_id = message_or_call.chat.id
        if is_channel_member(user_id):
            add_user(user_id)
            return True
        send_join_prompt(chat_id, reply_to_message_id=message_or_call.message_id)
        return False


# --- State Trackers ---
user_states = {}
user_texts = {}

LANGUAGES = [
    ("Amharic 🇪🇹", "am"), ("Oromo 🟢", "om"),
    ("Somali 🔵", "so"), ("Tigrinya 🟡", "ti"),
    ("English 🇬🇧", "en"), ("Arabic 🇸🇦", "ar"),
    ("French 🇫🇷", "fr"), ("German 🇩🇪", "de"),
    ("Spanish 🇪🇸", "es"), ("Portuguese 🇵🇹", "pt"),
    ("Italian 🇮🇹", "it"), ("Russian 🇷🇺", "ru")
]


def split_text(text, limit=4000):
    """Split long input into chunks suitable for translators."""
    chunks = []
    remaining = text.strip()
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind('\n', 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind(' ', 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    return [chunk for chunk in chunks if chunk]


def split_telegram_text(text, limit=4000):
    """Split output below Telegram's 4096-character message limit."""
    parts = []
    remaining = text
    while len(remaining) > limit:
        cut = remaining.rfind('\n', 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind(' ', 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        parts.append(remaining)
    return parts


def _translate_via_gtx(chunk, target_lang, timeout=10):
    """Fallback request using Google's public gtx endpoint."""
    params = urllib.parse.urlencode({
        "client": "gtx",
        "sl": "auto",
        "tl": target_lang,
        "dt": "t",
        "q": chunk,
    })
    url = f"https://translate.googleapis.com/translate_a/single?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    if not data or not data[0]:
        raise ValueError("Empty response from gtx endpoint.")

    translated_parts = [item[0] for item in data[0] if item and item[0]]
    result = "".join(translated_parts).strip()
    if not result:
        raise ValueError("Blank translation from gtx endpoint.")
    return result


def translate_chunk(chunk, target_lang, retries=2):
    """Translate a single text chunk using GoogleTranslator with fallbacks and retries."""
    last_error = None

    for attempt in range(1, retries + 1):
        try:
            translated = GoogleTranslator(source='auto', target=target_lang).translate(chunk)
            if translated and translated.strip():
                return translated.strip()
            raise ValueError("GoogleTranslator returned empty text.")
        except Exception as e:
            last_error = e
            err_msg = str(e)
            if "TooManyRequests" in err_msg or "too many requests" in err_msg.lower():
                break
            print(f"[GoogleTranslator attempt {attempt}/{retries}] target={target_lang}: {e}")
            if attempt < retries:
                time.sleep(1.5)

    # Fallback 1: Public gtx endpoint
    try:
        return _translate_via_gtx(chunk, target_lang)
    except Exception as gtx_err:
        last_error = gtx_err
        print(f"[GTX fallback] target={target_lang}: {gtx_err}")

    # Fallback 2: MyMemoryTranslator
    try:
        fallback_target = target_lang
        if target_lang == "om":
            fallback_target = "orm"
        elif target_lang == "ti":
            fallback_target = "tir"

        translated = MyMemoryTranslator(source='auto', target=fallback_target).translate(chunk)
        if translated and translated.strip():
            return translated.strip()
    except Exception as fallback_err:
        last_error = fallback_err
        print(f"[MyMemoryTranslator fallback] target={target_lang}: {fallback_err}")

    raise last_error


def send_broadcast_message(admin_chat_id, text_to_send):
    """Send a broadcast message to all stored users."""
    users = get_all_users()
    if not users:
        bot.send_message(admin_chat_id, "⚠️ በዳታቤዝ ውስጥ የተመዘገበ ተጠቃሚ የለም።")
        return

    status_msg = bot.send_message(
        admin_chat_id,
        f"📣 መልዕክቱን ለ {len(users)} ተጠቃሚዎች በመላክ ላይ ነኝ...",
    )

    sent_count = 0
    failed_count = 0

    for uid in users:
        try:
            bot.send_message(uid, text_to_send)
            sent_count += 1
            time.sleep(0.05)
        except Exception as e:
            failed_count += 1
            print(f"[BROADCAST FAIL] user_id={uid}: {e}")

    report = (
        "✅ የመልዕክት ስርጭት (Broadcast) ተጠናቋል!\n\n"
        f"👥 አጠቃላይ ተጠቃሚዎች: {len(users)}\n"
        f"✉️ የደረሳቸው: {sent_count}\n"
        f"⚠️ ያልደረሳቸው (Blocked/Inactive): {failed_count}"
    )
    try:
        bot.edit_message_text(report, chat_id=admin_chat_id, message_id=status_msg.message_id)
    except Exception:
        bot.send_message(admin_chat_id, report)


# --- Join Check Callback ---
@bot.callback_query_handler(func=lambda call: call.data == "check_join")
def check_join_callback(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    if is_channel_member(user_id):
        add_user(user_id)
        bot.answer_callback_query(call.id, "✅ እናመሰግናለን! ቻናሉን ተቀላቅለዋል።")
        try:
            bot.delete_message(chat_id, call.message.message_id)
        except Exception:
            pass
        user_name = call.from_user.first_name or 'there'
        welcome_text = (
            f"🌟 👋 {user_name} እንኳን በደህና መጡ!! 🌟\n\n"
            "ይህ ቦት ሁለት ጠቃሚ ነገሮች ያደርግልዎታል፦\n"
            "1️⃣ ጽሁፍ በቋንቋ መቀየር (ትርጉም)\n"
            "2️⃣ ከምስል ጽሁፍ መውጣት (OCR)\n\n"
            "📝 ትርጉም ለማድረግ:\n"
            "➻ የሚፈልጉትን ጽሑፍ ይላኩ፤ ከዚያ ከስር ቋንቋ ይምረጡ።\n"
            "➻ ምስል ለመቀየር OCR የሚለውን ይጫኑ፤ ከዚያ ምስል ይላኩ።"
        )
        markup = types.InlineKeyboardMarkup(row_width=2)
        btn1 = types.InlineKeyboardButton("📺 Our Channel", url=REQUIRED_CHANNEL_URL)
        btn2 = types.InlineKeyboardButton("👨‍💻 Creator", url="https://t.me/th_ug_life")
        btn_ocr = types.InlineKeyboardButton("📸 OCR (Image to Text)", callback_data="start_ocr")
        markup.add(btn1, btn2)
        markup.add(btn_ocr)
        bot.send_message(chat_id, welcome_text, reply_markup=markup)
    else:
        bot.answer_callback_query(
            call.id,
            "❌ ገና ቻናሉን አልተቀላቀሉም! መጀመሪያ Join Channel ተጭነው ይቀላቀሉ።",
            show_alert=True,
        )


# --- Start Command & Welcome Message ---
@bot.message_handler(commands=['start'])
def send_welcome(message):
    if not ensure_joined(message):
        return
    user_name = message.from_user.first_name or 'there'
    welcome_text = (
        f"🌟 👋 {user_name} እንኳን በደህና መጡ!! 🌟\n\n"
        "ይህ ቦት ሁለት ጠቃሚ ነገሮች ያደርግልዎታል፦\n"
        "1️⃣ ጽሁፍ በቋንቋ መቀየር (ትርጉም)\n"
        "2️⃣ ከምስል ጽሁፍ መውጣት (OCR)\n\n"
        "📝 ትርጉም ለማድረግ:\n"
        "➻ የሚፈልጉትን ጽሑፍ ይላኩ፤ ከዚያ ከስር ቋንቋ ይምረጡ።\n"
        "➻ ምስል ለመቀየር OCR የሚለውን ይጫኑ፤ ከዚያ ምስል ይላኩ።"
    )

    markup = types.InlineKeyboardMarkup(row_width=2)
    btn1 = types.InlineKeyboardButton("📺 Our Channel", url=REQUIRED_CHANNEL_URL)
    btn2 = types.InlineKeyboardButton("👨‍💻 Creator", url="https://t.me/th_ug_life")
    btn_ocr = types.InlineKeyboardButton("📸 OCR (Image to Text)", callback_data="start_ocr")
    markup.add(btn1, btn2)
    markup.add(btn_ocr)
    bot.send_message(message.chat.id, welcome_text, reply_markup=markup)


# --- About, Help, Stats & Broadcast Commands ---
@bot.message_handler(commands=['about'])
def about_command(message):
    if not ensure_joined(message):
        return
    about_text = (
        "ℹ️ ስለ ቦቱ (About Us)\n\n"
        "🤖 Vision Translator Bot የእለት ተእለት የትርጉም እና የጽሑፍ ልወጣ ስራዎችን ለማቃለል ነው።\n\n"
        "✨ ዋና ዋና አገልግሎቶቻችን:\n"
        "🔹 በተለያዩ ቋንቋዎች የጽሑፍ ትርጉም\n"
        "🔹 ምስልን ወደ ጽሑፍ መቀየር (OCR)\n\n"
        "👨‍💻 አዘጋጅ: @th_ug_life\n"
        "📢 ቻናል: @ethio_vision_tools\n\n"
        "💡 አስተያየት ወይም ጥያቄ ካሎት አዘጋጁን ማነጋገር ይችላሉ!"
    )
    bot.send_message(message.chat.id, about_text, disable_web_page_preview=True)


@bot.message_handler(commands=['help'])
def help_command(message):
    if not ensure_joined(message):
        return
    help_text = (
        "🆘 የእገዛ ማዕከል (Help Center)\n\n"
        "ቦቱን እንዴት መጠቀም እንደሚችሉ:\n\n"
        "1️⃣ ትርጉም (Translation):\n"
        "➻ መተርጎም የሚፈልጉትን ጽሑፍ ይላኩ።\n"
        "➻ የቋንቋ መምረጫ ይመጣል፤ ቋንቋ ሲመርጡ ይተረጎማል።\n\n"
        "2️⃣ ምስል ወደ ጽሑፍ (OCR):\n"
        "➻ /start ብለው 📸 OCR ቁልፍን ይጫኑ።\n"
        "➻ ጽሑፍ ያለበትን ምስል ይላኩ።\n\n"
        "/start - ቦቱን ለማስጀመር\n"
        "/about - ስለ ቦቱ ለማወቅ\n"
        "/stats - የተጠቃሚዎች ቁጥር (Admin ብቻ)\n"
        "/broadcast - ለሁሉም ተጠቃሚ መልዕክት መላክ (Admin ብቻ)"
    )
    bot.send_message(message.chat.id, help_text)


@bot.message_handler(commands=['stats'])
def stats_command(message):
    if not ensure_joined(message):
        return
    if message.chat.id == ADMIN_ID:
        cursor.execute('SELECT COUNT(*) FROM users')
        count = cursor.fetchone()[0]
        stats_text = (
            "📊 የቦት ስታትስቲክስ (Bot Stats)\n\n"
            f"👥 አጠቃላይ ተጠቃሚዎች: {count}\n\n"
            "📈 ይህ መረጃ ለAdmin ብቻ ነው።"
        )
        bot.send_message(message.chat.id, stats_text)
    else:
        bot.send_message(message.chat.id, "⚠️ ይቅርታ! ይህን ትዕዛዝ መጠቀም የሚችለው Admin ብቻ ነው።")


@bot.message_handler(commands=['broadcast'])
def broadcast_command(message):
    if message.from_user.id != ADMIN_ID:
        bot.send_message(message.chat.id, "⚠️ ይቅርታ! ይህን ትዕዛዝ መጠቀም የሚችለው Admin ብቻ ነው።")
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) == 2 and parts[1].strip():
        send_broadcast_message(message.chat.id, parts[1].strip())
    else:
        user_states[message.chat.id] = 'waiting_for_broadcast'
        bot.send_message(
            message.chat.id,
            "📣 ለሁሉም ተጠቃሚዎች የሚላከውን መልዕክት አሁን ይጻፉ (ለመሰረዝ /cancel ይበሉ)፦",
        )


# --- OCR ---
@bot.callback_query_handler(func=lambda call: call.data == "start_ocr")
def ocr_callback(call):
    if not ensure_joined(call):
        return
    user_states[call.message.chat.id] = 'waiting_for_image'
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, "📸 እሺ! ጽሑፍ ያለበትን ምስል አሁን ይላኩልኝ...")


@bot.message_handler(content_types=['photo'])
def handle_image(message):
    if not ensure_joined(message):
        return
    if user_states.get(message.chat.id) != 'waiting_for_image':
        bot.reply_to(message, "⚠️ ምስልን ወደ ጽሑፍ ለመቀየር /start ብለው 📸 OCR ቁልፍን ይጫኑ።")
        return

    msg = bot.reply_to(message, "⏳ ምስሉን በማንበብ ላይ ነኝ፣ እባክዎ ይጠብቁ...")
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        img = Image.open(io.BytesIO(downloaded_file)).convert('L')
        extracted_text = pytesseract.image_to_string(img).strip()

        if extracted_text:
            parts = split_telegram_text("✅ የተገኘ ጽሑፍ (OCR Result):\n\n" + extracted_text)
            bot.edit_message_text(parts[0], chat_id=message.chat.id, message_id=msg.message_id)
            for part in parts[1:]:
                bot.send_message(message.chat.id, part)
        else:
            bot.edit_message_text("⚠️ ከምስሉ ላይ ግልጽ ጽሑፍ ማግኘት አልቻልኩም። እባክዎ ጥራት ያለው ምስል ይላኩ።", chat_id=message.chat.id, message_id=msg.message_id)
    except Exception:
        print('OCR ERROR:')
        traceback.print_exc()
        bot.edit_message_text("❌ ምስሉን በማንበብ ጊዜ የቴክኒክ ስህተት ተፈጥሯል።", chat_id=message.chat.id, message_id=msg.message_id)
    finally:
        user_states[message.chat.id] = None


# --- Text Translation Handler ---
@bot.message_handler(func=lambda message: bool(message.text))
def handle_text(message):
    if user_states.get(message.chat.id) == 'waiting_for_broadcast' and message.from_user.id == ADMIN_ID:
        user_states[message.chat.id] = None
        if message.text.strip() == '/cancel':
            bot.send_message(message.chat.id, "❌ የመልዕክት ስርጭቱ ተሰርዟል።")
            return
        send_broadcast_message(message.chat.id, message.text)
        return

    if not ensure_joined(message):
        return
    if message.text.startswith('/'):
        return

    user_texts[message.chat.id] = message.text
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = [types.InlineKeyboardButton(name, callback_data=f"lang_{code}") for name, code in LANGUAGES]
    markup.add(*buttons)
    bot.reply_to(message, "👇 Select your target language (የሚፈልጉትን ቋንቋ ይምረጡ):", reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data.startswith("lang_"))
def lang_callback(call):
    if not ensure_joined(call):
        return
    chat_id = call.message.chat.id
    target_lang = call.data.split("_", 1)[1]
    original_text = user_texts.get(chat_id)

    if not original_text or not original_text.strip():
        bot.answer_callback_query(call.id, "⚠️ ጽሑፉ አልተገኘም፤ እባክዎ እንደገና ይላኩ።")
        return

    bot.answer_callback_query(call.id, "እየተረጎምኩ ነው...")
    bot.edit_message_text("⏳ እየተረጎምኩ ነው (Translating)...", chat_id=chat_id, message_id=call.message.message_id)

    try:
        source_chunks = split_text(original_text)
        translated_chunks = []
        for chunk in source_chunks:
            translated_part = translate_chunk(chunk, target_lang, retries=2)
            translated_chunks.append(translated_part)

        lang_name = next((name for name, code in LANGUAGES if code == target_lang), target_lang)
        result = f"🌍 ትርጉም ({lang_name}):\n\n" + "\n\n".join(translated_chunks)
        output_parts = split_telegram_text(result)
        bot.edit_message_text(output_parts[0], chat_id=chat_id, message_id=call.message.message_id)
        for part in output_parts[1:]:
            bot.send_message(chat_id, part)
    except Exception:
        print(f"TRANSLATION ERROR (target_lang={target_lang}):")
        traceback.print_exc()
        try:
            bot.edit_message_text(
                "❌ ይቅርታ! ጽሑፉን መተርጎም አልተቻለም።\n"
                "💡 እባክዎ ትንሽ ቆይተው እንደገና ይሞክሩ።",
                chat_id=chat_id,
                message_id=call.message.message_id,
            )
        except Exception:
            traceback.print_exc()


if __name__ == '__main__':
    print('Vision Translator Bot is starting...')
    bot.infinity_polling(timeout=60, long_polling_timeout=60)
    
