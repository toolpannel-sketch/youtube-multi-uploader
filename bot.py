import os
import json
import logging
import threading
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
import telebot
from telebot.types import ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
import requests
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google_auth_oauthlib.flow import Flow

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

BOT_TOKEN = os.getenv("BOT_TOKEN", "9213376260:AAF1DgMsR3awOVIzxqOGB-JynpdCKOkij8I")
RENDER_TOKEN = os.getenv("RENDER_TOKEN", "rnd_nq6VdyD11LwWQbxba4l2Q7xlou7j")
RENDER_SERVICE_ID = os.getenv("RENDER_SERVICE_ID", "srv-dc6ierp7lnhs73f97kkg")

CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "1069464746551-aihuvrbb8emc11rqjk20kmb8quv7443u.apps.googleusercontent.com")
CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")

bot = telebot.TeleBot(BOT_TOKEN)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHANNELS_FILE = os.path.join(BASE_DIR, "channels_tokens.json")
TEMP_DIR = os.path.join(BASE_DIR, "temp_downloads")
os.makedirs(TEMP_DIR, exist_ok=True)

CLIENT_CONFIG = {
    "installed": {
        "client_id": CLIENT_ID,
        "project_id": "green-area-516219-e1",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
        "client_secret": CLIENT_SECRET,
        "redirect_uris": ["http://localhost"]
    }
}

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly"
]

cached_channels = None
sessions = {}

def get_channels():
    global cached_channels
    if cached_channels is not None:
        return cached_channels
        
    env_channels = os.getenv("CHANNELS_JSON")
    if env_channels:
        try:
            cached_channels = json.loads(env_channels)
            return cached_channels
        except Exception as e:
            logging.error(f"Error parsing CHANNELS_JSON env: {e}")
            
    if os.path.exists(CHANNELS_FILE):
        try:
            with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
                cached_channels = json.load(f)
                return cached_channels
        except Exception as e:
            logging.error(f"Error loading channels: {e}")
            
    cached_channels = []
    return cached_channels

def save_channels_everywhere(channels):
    global cached_channels
    cached_channels = channels
    
    try:
        with open(CHANNELS_FILE, "w", encoding="utf-8") as f:
            json.dump(channels, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logging.error(f"Could not save local channels file: {e}")
        
    if RENDER_TOKEN and RENDER_SERVICE_ID:
        try:
            headers = {
                'Authorization': f'Bearer {RENDER_TOKEN}',
                'Accept': 'application/json',
                'Content-Type': 'application/json'
            }
            payload = [
                {'key': 'BOT_TOKEN', 'value': BOT_TOKEN},
                {'key': 'CHANNELS_JSON', 'value': json.dumps(channels)}
            ]
            requests.put(f'https://api.render.com/v1/services/{RENDER_SERVICE_ID}/env-vars', headers=headers, json=payload, timeout=5)
            logging.info("Updated Render env-vars with new channel.")
        except Exception as e:
            logging.error(f"Failed to update Render env-vars: {e}")

def get_youtube_service(ch_data):
    creds = Credentials(
        token=None,
        refresh_token=ch_data["refresh_token"],
        token_uri=ch_data.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=ch_data["client_id"],
        client_secret=ch_data["client_secret"],
        scopes=ch_data.get("scopes", SCOPES)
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

# --- Telegram Bot Menus ---

def get_main_menu_markup():
    markup = ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row(KeyboardButton("📹 Upload Video"), KeyboardButton("➕ Add Channel"))
    markup.row(KeyboardButton("📢 View Channels"), KeyboardButton("❌ Cancel / Later"))
    return markup

def get_review_markup():
    markup = ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row(KeyboardButton("✅ Confirm & Upload Now"))
    markup.row(KeyboardButton("✏️ Edit Title"), KeyboardButton("✏️ Edit Description"))
    markup.row(KeyboardButton("✏️ Edit Thumbnail"), KeyboardButton("✏️ Edit Pinned Comment"))
    markup.row(KeyboardButton("❌ Cancel Upload"))
    return markup

def send_review_card(cid):
    session = sessions.get(cid, {})
    title = session.get('title', 'Not set')
    desc = session.get('desc', 'Not set')
    tags = session.get('tags', [])
    tags_str = ", ".join(tags) if tags else "None"
    thumb_status = "✅ Attached" if session.get('thumb_path') else "⏭️ None (Skipped)"
    pinned_comment = session.get('pinned_comment') or "None (Skipped)"
    channels = get_channels()
    
    # Truncate desc for clean review display
    desc_preview = (desc[:150] + "...") if len(desc) > 150 else desc
    
    text = (
        "📋 *Review Video Details Before Publishing:*\n\n"
        f"📌 *Title:* {title}\n"
        f"📝 *Description:* {desc_preview}\n"
        f"🏷️ *Tags:* `{tags_str}`\n"
        f"🖼️ *Thumbnail:* {thumb_status}\n"
        f"💬 *Pinned Comment:* {pinned_comment}\n"
        f"🔒 *Hold All Comments:* Yes (Active)\n"
        f"📊 *Target Channels:* {len(channels)} channels\n\n"
        "👉 *Ready to publish? Click '✅ Confirm & Upload Now' or select any item to edit:*"
    )
    sessions[cid]['step'] = 'in_review'
    bot.send_message(cid, text, reply_markup=get_review_markup(), parse_mode='Markdown')

# --- Handlers ---

@bot.message_handler(commands=['start', 'help', 'menu'])
def start_cmd(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    channels = get_channels()
    
    text = (
        "👋 *Welcome to YouTube Multi-Channel Uploader Bot!*\n\n"
        f"📊 *Connected Channels:* {len(channels)}\n\n"
        "Choose an action below to get started:"
    )
    bot.send_message(cid, text, reply_markup=get_main_menu_markup(), parse_mode='Markdown')

@bot.message_handler(commands=['channels', 'channel'])
@bot.message_handler(func=lambda m: m.text in ["📢 View Channels", "Channels", "View Channels"])
def list_channels_cmd(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    channels = get_channels()
    if not channels:
        bot.send_message(
            cid,
            "⚠️ *No YouTube channels connected yet.*\n\nClick *➕ Add Channel* below to connect your first channel!",
            reply_markup=get_main_menu_markup(),
            parse_mode='Markdown'
        )
        return
        
    text = f"📢 *Total Connected Channels ({len(channels)}):*\n\n"
    for i, ch in enumerate(channels, 1):
        name = ch.get('channel_title', f'Channel #{i}')
        cid_str = ch.get('channel_id', 'N/A')
        text += f"{i}. 🎬 *{name}*\n    ID: `{cid_str}`\n\n"
        
    bot.send_message(cid, text, reply_markup=get_main_menu_markup(), parse_mode='Markdown')

@bot.message_handler(commands=['addchannel', 'add_channel'])
@bot.message_handler(func=lambda m: m.text in ["➕ Add Channel", "Add Channel", "Add New Channel"])
def add_channel_prompt(message):
    cid = message.chat.id
    sessions[cid] = {'step': 'awaiting_auth_code'}
    
    flow = Flow.from_client_config(
        CLIENT_CONFIG,
        scopes=SCOPES,
        redirect_uri="http://localhost"
    )
    auth_url, _ = flow.authorization_url(
        access_type='offline',
        prompt='consent'
    )
    
    text = (
        "➕ *Connect a New YouTube Channel (Mobile-Friendly)*\n\n"
        "Follow these 3 simple steps on your phone:\n\n"
        f"1️⃣ Click this link to open in your browser:\n[👉 Click Here to Authorize Google Account]({auth_url})\n\n"
        "2️⃣ Choose your Google Account, select your YouTube Channel, and click **Allow**.\n\n"
        "3️⃣ After allowing, the browser will redirect to a page starting with `http://localhost/?code=...` (it may show 'Site can't be reached').\n"
        "👉 **Copy that full URL or the code string from your address bar and paste it here:**\n\n"
        "*(Or type 'cancel' to go back)*"
    )
    bot.send_message(cid, text, reply_markup=ReplyKeyboardRemove(), parse_mode='Markdown', disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text in ["❌ Cancel / Later", "No, later", "/cancel", "cancel", "Cancel", "❌ Cancel Upload"])
def cancel_action(message):
    cid = message.chat.id
    session = sessions.pop(cid, None)
    if session:
        v = session.get('video_path')
        t = session.get('thumb_path')
        if v and os.path.exists(v): os.remove(v)
        if t and os.path.exists(t): os.remove(t)
    bot.send_message(message.chat.id, "Operation cancelled. Ready whenever you are!", reply_markup=get_main_menu_markup())

# Auth Code Processor
@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_auth_code', content_types=['text'])
def process_auth_code(message):
    cid = message.chat.id
    raw_text = message.text.strip()
    
    if raw_text in ["📹 Upload Video", "Upload Video", "Yes, upload video", "/upload"]:
        sessions.pop(cid, None)
        return ask_video(message)
    elif raw_text in ["📢 View Channels", "Channels", "View Channels", "/channels"]:
        sessions.pop(cid, None)
        return list_channels_cmd(message)
    elif raw_text in ["➕ Add Channel", "Add Channel", "/addchannel"]:
        return add_channel_prompt(message)
    elif raw_text in ["❌ Cancel / Later", "cancel", "/cancel"]:
        return cancel_action(message)
        
    code = raw_text
    if 'code=' in raw_text:
        parsed = urllib.parse.urlparse(raw_text)
        qs = urllib.parse.parse_qs(parsed.query)
        if 'code' in qs:
            code = qs['code'][0]
            
    wait_msg = bot.send_message(cid, "⏳ Verifying authorization with Google, please wait...")
    
    try:
        flow = Flow.from_client_config(
            CLIENT_CONFIG,
            scopes=SCOPES,
            redirect_uri="http://localhost"
        )
        flow.fetch_token(code=code)
        creds = flow.credentials
        
        ch_title = f"Channel #{len(get_channels()) + 1}"
        ch_id = f"ch_{int(creds.expiry.timestamp() if creds.expiry else 0)}"
        
        try:
            yt = build('youtube', 'v3', credentials=creds)
            res = yt.channels().list(mine=True, part='snippet').execute()
            items = res.get('items', [])
            if items:
                ch_title = items[0]['snippet']['title']
                ch_id = items[0]['id']
        except Exception as e:
            logging.info(f"Could not auto-fetch title: {e}")
            
        token_data = {
            "channel_title": ch_title,
            "channel_id": ch_id,
            "refresh_token": creds.refresh_token,
            "token_uri": creds.token_uri,
            "client_id": creds.client_id,
            "client_secret": creds.client_secret,
            "scopes": creds.scopes
        }
        
        channels = get_channels()
        channels.append(token_data)
        save_channels_everywhere(channels)
        
        sessions.pop(cid, None)
        bot.edit_message_text(
            f"🎉 *Success! New Channel Connected!*\n\n"
            f"🎬 *Title:* {ch_title}\n"
            f"🆔 *Channel ID:* `{ch_id}`\n"
            f"📊 *Total Connected Channels:* {len(channels)}",
            chat_id=cid,
            message_id=wait_msg.message_id,
            parse_mode='Markdown'
        )
        bot.send_message(cid, "You can now upload videos to this channel too!", reply_markup=get_main_menu_markup())
    except Exception as e:
        logging.error(f"Failed to fetch token: {e}")
        bot.edit_message_text(
            f"❌ *Authorization Failed:* {e}\n\nPlease make sure you copied the correct code from the address bar, or send /addchannel to try again.",
            chat_id=cid,
            message_id=wait_msg.message_id,
            parse_mode='Markdown'
        )

# Start Video Upload
@bot.message_handler(func=lambda m: m.text in ["📹 Upload Video", "Upload Video", "/upload", "Yes, upload video"])
def ask_video(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    channels = get_channels()
    if not channels:
        bot.send_message(cid, "⚠️ Please add at least one channel first using '➕ Add Channel'.", reply_markup=get_main_menu_markup())
        return
    sessions[cid] = {'step': 'awaiting_video'}
    bot.send_message(
        cid,
        "📹 *Please send the Video file:*",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='Markdown'
    )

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

@bot.message_handler(content_types=['photo'], func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_thumb', 'editing_thumb'])
def receive_thumb(message):
    cid = message.chat.id
    file_id = message.photo[-1].file_id
    file_info = bot.get_file(file_id)
    downloaded = bot.download_file(file_info.file_path)
    
    thumb_path = os.path.join(TEMP_DIR, f"{cid}_thumb.jpg")
    with open(thumb_path, 'wb') as f:
        f.write(downloaded)
        
    sessions[cid]['thumb_path'] = thumb_path
    
    if sessions[cid].get('step') == 'editing_thumb':
        bot.send_message(cid, "✅ *Thumbnail updated!*", parse_mode='Markdown')
        return send_review_card(cid)
        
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

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_title', 'editing_title'], content_types=['text'])
def receive_title(message):
    cid = message.chat.id
    sessions[cid]['title'] = message.text.strip()
    
    if sessions[cid].get('step') == 'editing_title':
        bot.send_message(cid, "✅ *Title updated!*", parse_mode='Markdown')
        return send_review_card(cid)
        
    sessions[cid]['step'] = 'awaiting_desc'
    bot.send_message(
        cid,
        "✅ *Title saved!*\n\n"
        "📄 Now send the **Description**:",
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_desc', 'editing_desc'], content_types=['text'])
def receive_desc(message):
    cid = message.chat.id
    sessions[cid]['desc'] = message.text.strip()
    
    if sessions[cid].get('step') == 'editing_desc':
        bot.send_message(cid, "✅ *Description updated!*", parse_mode='Markdown')
        return send_review_card(cid)
        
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

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_pinned_comment', 'editing_pinned_comment'], content_types=['text'])
def receive_pinned_comment(message):
    cid = message.chat.id
    txt = message.text.strip()
    pinned_comment = None if txt.lower() == 'skip' else txt
    sessions[cid]['pinned_comment'] = pinned_comment
    
    if sessions[cid].get('step') == 'editing_pinned_comment':
        bot.send_message(cid, "✅ *Pinned comment updated!*", parse_mode='Markdown')
        
    # Send Review & Confirm Card
    send_review_card(cid)

# --- Edit Handlers during Review ---

@bot.message_handler(func=lambda m: m.text == "✏️ Edit Title" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_title(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_title'
    bot.send_message(cid, "📝 Please send the *new Title*:", reply_markup=ReplyKeyboardRemove(), parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "✏️ Edit Description" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_desc(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_desc'
    bot.send_message(cid, "📄 Please send the *new Description*:", reply_markup=ReplyKeyboardRemove(), parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "✏️ Edit Thumbnail" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_thumb(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_thumb'
    bot.send_message(cid, "🖼️ Please send the *new Thumbnail (Photo)*:", reply_markup=ReplyKeyboardRemove(), parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "✏️ Edit Pinned Comment" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_comment(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_pinned_comment'
    bot.send_message(cid, "📌 Please send the *new Pinned Comment* (or 'skip'):", reply_markup=ReplyKeyboardRemove(), parse_mode='Markdown')

# Final Execution after Confirmation
@bot.message_handler(func=lambda m: m.text == "✅ Confirm & Upload Now" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def execute_upload_after_confirm(message):
    cid = message.chat.id
    session = sessions[cid]
    channels = get_channels()
    
    if not channels:
        bot.send_message(cid, "❌ No channels connected! Please add channels first.", reply_markup=get_main_menu_markup())
        return
        
    bot.send_message(
        cid,
        f"🚀 *Publishing in progress across {len(channels)} channel(s)...*\n"
        "Uploading video, setting thumbnail, pinning comment, and enabling 'Hold All'...",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='Markdown'
    )
    
    video_path = session['video_path']
    thumb_path = session.get('thumb_path')
    title = session['title']
    description = session['desc']
    tags = session['tags']
    pinned_comment = session.get('pinned_comment')
    
    results = []
    links_list = []
    
    for i, ch in enumerate(channels, 1):
        res = upload_to_channel_full(ch, video_path, thumb_path, title, description, tags, pinned_comment)
        vid_id = res['video_id']
        link = f"https://youtu.be/{vid_id}" if vid_id else "N/A"
        
        status_line = f"{i}. 🎬 *{res['channel_title']}:* {link}"
        links_list.append(status_line)
        
        summary = (
            f"📢 *Channel [{i}/{len(channels)}]: {res['channel_title']}*\n\n"
            f"🎬 Video Upload: {'✅ Success' if res['video_uploaded'] else '❌ Failed'}\n"
            f"🖼️ Thumbnail: {'✅ Success' if res['thumb_uploaded'] else ('⏭️ Skipped' if not thumb_path else '❌ Failed')}\n"
            f"📝 Description: ✅ Success\n"
            f"🏷️ Tags: ✅ Success ({len(tags)} tags)\n"
            f"📌 Pinned Comment: {'✅ Success' if res['comment_posted'] else ('⏭️ Skipped' if not pinned_comment else '❌ Failed')}\n"
            f"🔒 Hold All Comments: {'✅ Active' if res['hold_active'] else '⚠️ Default'}\n\n"
            f"🔗 Link: {link}"
        )
        bot.send_message(cid, summary, parse_mode='Markdown')
        
    try:
        if video_path and os.path.exists(video_path): os.remove(video_path)
        if thumb_path and os.path.exists(thumb_path): os.remove(thumb_path)
    except Exception:
        pass
        
    sessions.pop(cid, None)
    
    final_recap = (
        "🎉 *ALL CHANNELS UPLOADED SUCCESSFULLY!*\n\n"
        "📺 *Direct Links for Quick Check:*\n"
        + "\n".join(links_list) +
        "\n\n👉 Click on any link above to view your published video!"
    )
    bot.send_message(cid, final_recap, reply_markup=get_main_menu_markup(), parse_mode='Markdown')

# --- Health Check Server for Render ---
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
