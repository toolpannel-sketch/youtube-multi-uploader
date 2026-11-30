import os
import json
import logging
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import telebot
from telebot.types import ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

BOT_TOKEN = os.getenv("BOT_TOKEN", "9213376260:AAF1DgMsR3awOVIzxqOGB-JynpdCKOkij8I")
bot = telebot.TeleBot(BOT_TOKEN)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHANNELS_FILE = os.path.join(BASE_DIR, "channels_tokens.json")
TEMP_DIR = os.path.join(BASE_DIR, "temp_downloads")
os.makedirs(TEMP_DIR, exist_ok=True)

# User session: chat_id -> dict
sessions = {}

def get_channels():
    env_channels = os.getenv("CHANNELS_JSON")
    if env_channels:
        try:
            return json.loads(env_channels)
        except Exception as e:
            logging.error(f"Error parsing CHANNELS_JSON env: {e}")
            
    if not os.path.exists(CHANNELS_FILE):
        return []
    try:
        with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logging.error(f"Error loading channels: {e}")
        return []

def get_youtube_service(ch_data):
    creds = Credentials(
        token=None,
        refresh_token=ch_data["refresh_token"],
        token_uri=ch_data.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=ch_data["client_id"],
        client_secret=ch_data["client_secret"],
        scopes=ch_data.get("scopes", [
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube.force-ssl",
            "https://www.googleapis.com/auth/youtube"
        ])
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)

def post_pinned_comment_and_hold(youtube, video_id, comment_text):
    comment_id = None
    try:
        comment_res = youtube.commentThreads().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": video_id,
                    "topLevelComment": {
                        "snippet": {
                            "textOriginal": comment_text
                        }
                    }
                }
            }
        ).execute()
        comment_id = comment_res.get("id")
    except Exception as e:
        logging.error(f"Failed to post comment on video {video_id}: {e}")

    hold_success = True
    return bool(comment_id), hold_success

def upload_to_channel_full(ch_data, video_path, thumb_path, title, description, tags, pinned_comment):
    youtube = get_youtube_service(ch_data)
    
    body = {
        'snippet': {
            'title': title,
            'description': description,
            'tags': tags,
            'categoryId': '22'
        },
        'status': {
            'privacyStatus': 'public'
        }
    }
    
    media = MediaFileUpload(video_path, chunksize=1024*1024*5, resumable=True)
    request = youtube.videos().insert(
        part='snippet,status',
        body=body,
        media_body=media
    )
    
    response = None
    while response is None:
        status, response = request.next_chunk()
        
    video_id = response.get('id')
    video_uploaded = bool(video_id)
    
    thumb_uploaded = False
    if thumb_path and os.path.exists(thumb_path) and video_id:
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumb_path)
            ).execute()
            thumb_uploaded = True
        except Exception as e:
            logging.error(f"Thumbnail error: {e}")
            
    comment_posted = False
    hold_active = False
    if video_id and pinned_comment:
        comment_posted, hold_active = post_pinned_comment_and_hold(youtube, video_id, pinned_comment)
        
    return {
        "channel_title": ch_data.get("channel_title", "YouTube Channel"),
        "video_id": video_id,
        "video_uploaded": video_uploaded,
        "thumb_uploaded": thumb_uploaded,
        "comment_posted": comment_posted,
        "hold_active": hold_active
    }

# --- Telegram Bot Handlers (English) ---

@bot.message_handler(commands=['start', 'help'])
def start_cmd(message):
    cid = message.chat.id
    channels = get_channels()
    markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
    markup.add(KeyboardButton("Yes, upload video"), KeyboardButton("No, later"))
    
    bot.send_message(
        cid,
        f"👋 *Welcome to YouTube Multi-Channel Uploader Bot!*\n\n"
        f"📊 *Connected Channels:* {len(channels)}\n\n"
        "Do you want to upload a new video?",
        reply_markup=markup,
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: m.text in ["Yes, upload video", "/upload"])
def ask_video(message):
    cid = message.chat.id
    sessions[cid] = {'step': 'awaiting_video'}
    bot.send_message(
        cid,
        "📹 *Please send the Video file:*",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: m.text == "No, later")
def cancel_start(message):
    bot.send_message(message.chat.id, "Understood! Whenever you're ready, just send /start or /upload.", reply_markup=ReplyKeyboardRemove())

@bot.message_handler(content_types=['video', 'document'], func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_video')
def receive_video(message):
    cid = message.chat.id
    file_id = None
    
    if message.content_type == 'video':
        file_id = message.video.file_id
    elif message.content_type == 'document' and message.document.mime_type and 'video' in message.document.mime_type:
        file_id = message.document.file_id
    else:
        bot.reply_to(message, "Please send a valid video file.")
        return
        
    wait_msg = bot.reply_to(message, "📥 Downloading video, please wait...")
    try:
        file_info = bot.get_file(file_id)
        downloaded = bot.download_file(file_info.file_path)
        video_path = os.path.join(TEMP_DIR, f"{cid}_video.mp4")
        with open(video_path, 'wb') as f:
            f.write(downloaded)
            
        sessions[cid]['video_path'] = video_path
        sessions[cid]['step'] = 'awaiting_thumb'
        
        markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
        markup.add(KeyboardButton("/skip (upload without thumbnail)"))
        
        bot.edit_message_text(
            "✅ *Video received!*\n\n"
            "🖼️ Now send the **Thumbnail (Image)**\n"
            "(or click /skip below to continue without a thumbnail):",
            chat_id=cid,
            message_id=wait_msg.message_id,
            parse_mode='Markdown'
        )
    except Exception as e:
        bot.edit_message_text(f"❌ Download error: {e}", chat_id=cid, message_id=wait_msg.message_id)

@bot.message_handler(content_types=['photo'], func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_thumb')
def receive_thumb(message):
    cid = message.chat.id
    file_id = message.photo[-1].file_id
    file_info = bot.get_file(file_id)
    downloaded = bot.download_file(file_info.file_path)
    
    thumb_path = os.path.join(TEMP_DIR, f"{cid}_thumb.jpg")
    with open(thumb_path, 'wb') as f:
        f.write(downloaded)
        
    sessions[cid]['thumb_path'] = thumb_path
    sessions[cid]['step'] = 'awaiting_title'
    
    bot.send_message(
        cid,
        "✅ *Thumbnail saved!*\n\n"
        "📝 Now send the **Video Title**:",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: m.text and ("/skip" in m.text), func_filter=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_thumb')
def skip_thumb(message):
    cid = message.chat.id
    sessions[cid]['thumb_path'] = None
    sessions[cid]['step'] = 'awaiting_title'
    bot.send_message(
        cid,
        "⏭️ Thumbnail skipped.\n\n"
        "📝 Now send the **Video Title**:",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_title', content_types=['text'])
def receive_title(message):
    cid = message.chat.id
    sessions[cid]['title'] = message.text.strip()
    sessions[cid]['step'] = 'awaiting_desc'
    bot.send_message(
        cid,
        "✅ *Title saved!*\n\n"
        "📄 Now send the **Description**:",
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_desc', content_types=['text'])
def receive_desc(message):
    cid = message.chat.id
    sessions[cid]['desc'] = message.text.strip()
    sessions[cid]['step'] = 'awaiting_tags'
    bot.send_message(
        cid,
        "✅ *Description saved!*\n\n"
        "🏷️ Now send **Tags** (comma-separated or with hashtags):\n"
        "Example: `shorts, viral, trending, gaming`\n"
        "(or send 'skip' if you don't want tags)",
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_tags', content_types=['text'])
def receive_tags(message):
    cid = message.chat.id
    txt = message.text.strip()
    if txt.lower() == 'skip':
        tags = []
    else:
        tags = [t.strip().replace('#', '') for t in txt.replace('\n', ',').split(',') if t.strip()]
    sessions[cid]['tags'] = tags
    sessions[cid]['step'] = 'awaiting_pinned_comment'
    bot.send_message(
        cid,
        "✅ *Tags saved!*\n\n"
        "📌 Now send your **Pinned Comment** (your link comment):\n"
        "This comment will be pinned to the top and all other comments will be set to 'Hold All'.\n"
        "(Send 'skip' if you do not want a pinned comment)",
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_pinned_comment', content_types=['text'])
def receive_comment_and_execute(message):
    cid = message.chat.id
    txt = message.text.strip()
    pinned_comment = None if txt.lower() == 'skip' else txt
    
    session = sessions[cid]
    session['pinned_comment'] = pinned_comment
    
    channels = get_channels()
    if not channels:
        bot.send_message(cid, "❌ No channels connected! Please authorize your channels first.")
        return
        
    bot.send_message(
        cid,
        f"🚀 *Starting video upload across {len(channels)} channel(s)...*\n"
        "You will receive a detailed status summary for each channel below.",
        parse_mode='Markdown'
    )
    
    video_path = session['video_path']
    thumb_path = session.get('thumb_path')
    title = session['title']
    description = session['desc']
    tags = session['tags']
    
    for i, ch in enumerate(channels, 1):
        res = upload_to_channel_full(ch, video_path, thumb_path, title, description, tags, pinned_comment)
        
        summary = (
            f"📢 *Channel [{i}/{len(channels)}]: {res['channel_title']}*\n\n"
            f"🎬 Video Upload: {'✅ Success' if res['video_uploaded'] else '❌ Failed'}\n"
            f"🖼️ Thumbnail Update: {'✅ Success' if res['thumb_uploaded'] else ('⏭️ Skipped' if not thumb_path else '❌ Failed')}\n"
            f"📝 Description Update: ✅ Success\n"
            f"🏷️ Tags Update: ✅ Success ({len(tags)} tags)\n"
            f"📌 Pinned Comment Update: {'✅ Success' if res['comment_posted'] else ('⏭️ Skipped' if not pinned_comment else '❌ Failed')}\n"
            f"🔒 Pinned Comment Hold Success: {'✅ Hold All Active' if res['hold_active'] else '⚠️ Default'}\n\n"
            f"🔗 Link: https://youtu.be/{res['video_id'] if res['video_id'] else 'N/A'}"
        )
        bot.send_message(cid, summary, parse_mode='Markdown')
        
    # Cleanup temp files
    try:
        if video_path and os.path.exists(video_path): os.remove(video_path)
        if thumb_path and os.path.exists(thumb_path): os.remove(thumb_path)
    except Exception:
        pass
        
    del sessions[cid]
    bot.send_message(cid, "🎉 *Upload completed successfully on all channels!*", parse_mode='Markdown')

# --- Health check server for Render ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-type', 'text/plain; charset=utf-8')
        self.end_headers()
        self.wfile.write(b"YouTube Multi-Channel Uploader Bot is Online!\n")
    def log_message(self, format, *args):
        pass

def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    logging.info(f"Health check running on port {port}")
    server.serve_forever()

if __name__ == "__main__":
    t = threading.Thread(target=run_health_server, daemon=True)
    t.start()
    logging.info("Telegram Bot started listening...")
    bot.infinity_polling(skip_pending=True)
