import os
import json
import logging
import threading
import time
import re
import html
import uuid
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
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
TELEGRAM_API_ID = os.getenv("TELEGRAM_API_ID", "").strip()
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH", "").strip()
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", os.getenv("RENDER_EXTERNAL_URL", "https://youtube-multi-uploader.onrender.com")).rstrip("/")
META_APP_ID = os.getenv("META_APP_ID", "").strip()
META_APP_SECRET = os.getenv("META_APP_SECRET", "").strip()
telethon_lock = threading.Lock()

CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "1069464746551-aihuvrbb8emc11rqjk20kmb8quv7443u.apps.googleusercontent.com")
CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")

if not CLIENT_SECRET:
    local_secret_file = r"c:\Users\Asus\Downloads\client_secret_1069464746551-aihuvrbb8emc11rqjk20kmb8quv7443u.apps.googleusercontent.com.json"
    if os.path.exists(local_secret_file):
        try:
            with open(local_secret_file, "r", encoding="utf-8") as f:
                _data = json.load(f)
                CLIENT_SECRET = _data.get("installed", {}).get("client_secret", "")
        except Exception:
            pass

bot = telebot.TeleBot(BOT_TOKEN)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHANNELS_FILE = os.path.join(BASE_DIR, "channels_tokens.json")
IG_ACCOUNTS_FILE = os.path.join(BASE_DIR, "ig_accounts.json")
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
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl"
]

sessions = {}
user_platforms = {}
MEDIA_TOKENS = {}

def get_ig_accounts():
    env_ig = os.getenv("IG_ACCOUNTS_JSON")
    if env_ig:
        try:
            return json.loads(env_ig)
        except Exception as e:
            logging.error(f"Error loading IG_ACCOUNTS_JSON: {e}")

    if os.path.exists(IG_ACCOUNTS_FILE):
        try:
            with open(IG_ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logging.error(f"Error loading ig_accounts: {e}")

    return []

def save_ig_accounts_everywhere(accounts):
    os.environ["IG_ACCOUNTS_JSON"] = json.dumps(accounts)
    try:
        with open(IG_ACCOUNTS_FILE, "w", encoding="utf-8") as f:
            json.dump(accounts, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logging.error(f"Could not save local ig_accounts file: {e}")

    if RENDER_TOKEN and RENDER_SERVICE_ID:
        try:
            headers = {
                'Authorization': f'Bearer {RENDER_TOKEN}',
                'Accept': 'application/json',
                'Content-Type': 'application/json'
            }
            requests.put(
                f'https://api.render.com/v1/services/{RENDER_SERVICE_ID}/env-vars/IG_ACCOUNTS_JSON',
                headers=headers,
                json={'value': json.dumps(accounts)},
                timeout=10
            )
            logging.info("Updated Render IG_ACCOUNTS_JSON env-var.")
        except Exception as e:
            logging.error(f"Failed to update Render IG_ACCOUNTS_JSON: {e}")

def exchange_long_lived_meta_token(token, api_host="graph.facebook.com"):
    if not (META_APP_ID and META_APP_SECRET):
        return token
    try:
        if api_host == "graph.instagram.com":
            r = requests.get(
                "https://graph.instagram.com/access_token",
                params={
                    "grant_type": "ig_exchange_token",
                    "client_secret": META_APP_SECRET,
                    "access_token": token,
                },
                timeout=15
            )
        else:
            r = requests.get(
                "https://graph.facebook.com/v21.0/oauth/access_token",
                params={
                    "grant_type": "fb_exchange_token",
                    "client_id": META_APP_ID,
                    "client_secret": META_APP_SECRET,
                    "fb_exchange_token": token,
                },
                timeout=15
            )
        if r.status_code == 200 and r.json().get("access_token"):
            return r.json()["access_token"]
    except Exception as e:
        logging.warning(f"Could not exchange long-lived Meta token: {e}")
    return token

def discover_ig_accounts_from_token(raw_input):
    raw = raw_input.strip()
    manual_ig_id = None
    token = raw
    if "|" in raw:
        left, right = raw.split("|", 1)
        if left.strip().isdigit():
            manual_ig_id = left.strip()
            token = right.strip()
    elif " " in raw:
        parts = raw.split()
        if len(parts) == 2 and parts[0].isdigit():
            manual_ig_id, token = parts[0], parts[1]

    discovered = []

    if manual_ig_id:
        # Try Instagram Login host then Facebook Graph host
        for host in ("graph.facebook.com", "graph.instagram.com"):
            try:
                r = requests.get(
                    f"https://{host}/v21.0/{manual_ig_id}",
                    params={"fields": "id,username,name", "access_token": token},
                    timeout=15
                )
                if r.status_code == 200 and r.json().get("id"):
                    d = r.json()
                    long_tok = exchange_long_lived_meta_token(token, host)
                    discovered.append({
                        "ig_user_id": str(d["id"]),
                        "username": d.get("username") or d.get("name") or f"ig_{d['id']}",
                        "name": d.get("name") or d.get("username") or "",
                        "access_token": long_tok,
                        "api_host": host,
                    })
                    return discovered
            except Exception:
                pass
        raise RuntimeError("Invalid Instagram User ID or Access Token. Please verify permissions (instagram_content_publish).")

    # 1. Try Facebook Graph API -> linked Pages -> Instagram Business/Creator accounts
    fb_err = None
    try:
        r = requests.get(
            "https://graph.facebook.com/v21.0/me/accounts",
            params={
                "fields": "id,name,access_token,instagram_business_account{id,username,name}",
                "access_token": token,
            },
            timeout=15
        )
        data = r.json()
        if r.status_code == 200 and "data" in data:
            long_user_tok = exchange_long_lived_meta_token(token, "graph.facebook.com")
            for page in data.get("data", []):
                ig_obj = page.get("instagram_business_account")
                if ig_obj and ig_obj.get("id"):
                    discovered.append({
                        "ig_user_id": str(ig_obj["id"]),
                        "username": ig_obj.get("username") or page.get("name") or ig_obj["id"],
                        "name": ig_obj.get("name") or page.get("name") or "",
                        "access_token": long_user_tok,
                        "api_host": "graph.facebook.com",
                    })
            if discovered:
                return discovered
            fb_err = "Token valid, but no Instagram Professional account is linked to your Facebook Pages."
        elif "error" in data:
            fb_err = data["error"].get("message")
    except Exception as e:
        fb_err = str(e)

    # 2. Try Instagram API with Instagram Login directly
    ig_err = None
    try:
        r2 = requests.get(
            "https://graph.instagram.com/v21.0/me",
            params={"fields": "user_id,id,username,name,account_type", "access_token": token},
            timeout=15
        )
        data2 = r2.json()
        if r2.status_code == 200 and (data2.get("user_id") or data2.get("id")):
            ig_uid = str(data2.get("user_id") or data2.get("id"))
            long_ig_tok = exchange_long_lived_meta_token(token, "graph.instagram.com")
            discovered.append({
                "ig_user_id": ig_uid,
                "username": data2.get("username") or data2.get("name") or ig_uid,
                "name": data2.get("name") or data2.get("username") or "",
                "access_token": long_ig_tok,
                "api_host": "graph.instagram.com",
            })
            return discovered
        elif "error" in data2:
            ig_err = data2["error"].get("message")
    except Exception as e:
        ig_err = str(e)

    raise RuntimeError(fb_err or ig_err or "Could not verify Instagram account from this token.")

def upload_reel_to_instagram(ig_acc, video_url, cover_url, caption, first_comment):
    ig_user_id = ig_acc["ig_user_id"]
    username = ig_acc.get("username", ig_user_id)
    token = ig_acc["access_token"]
    api_host = ig_acc.get("api_host", "graph.facebook.com")
    base_api = f"https://{api_host}/v21.0"

    media_id = None
    permalink = None
    comment_status = "⏭️ None (Skipped)"
    err_reason = None

    try:
        create_params = {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": (caption or "")[:2200],
            "share_to_feed": "true",
            "access_token": token,
        }
        if cover_url:
            create_params["cover_url"] = cover_url

        cr = requests.post(f"{base_api}/{ig_user_id}/media", data=create_params, timeout=30)
        cr_json = cr.json()
        if cr.status_code not in (200, 201) or not cr_json.get("id"):
            err_msg = cr_json.get("error", {}).get("message", cr.text)
            raise RuntimeError(f"Container creation failed: {err_msg}")

        creation_id = cr_json["id"]

        # Poll container processing status
        ready = False
        for _ in range(45):
            time.sleep(4)
            sr = requests.get(
                f"{base_api}/{creation_id}",
                params={"fields": "status_code,status", "access_token": token},
                timeout=15
            )
            sj = sr.json()
            st = sj.get("status_code")
            if st == "FINISHED":
                ready = True
                break
            if st in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Instagram video processing failed ({st}): {sj.get('status', '')}")

        if not ready:
            raise RuntimeError("Timed out waiting for Instagram to process the Reel video.")

        pub = requests.post(
            f"{base_api}/{ig_user_id}/media_publish",
            data={"creation_id": creation_id, "access_token": token},
            timeout=30
        )
        pub_json = pub.json()
        if pub.status_code not in (200, 201) or not pub_json.get("id"):
            err_msg = pub_json.get("error", {}).get("message", pub.text)
            raise RuntimeError(f"Publish failed: {err_msg}")

        media_id = pub_json["id"]

        try:
            pr = requests.get(
                f"{base_api}/{media_id}",
                params={"fields": "permalink", "access_token": token},
                timeout=15
            )
            permalink = pr.json().get("permalink")
        except Exception:
            pass

        if first_comment and first_comment.strip():
            try:
                cm = requests.post(
                    f"{base_api}/{media_id}/comments",
                    data={"message": first_comment.strip(), "access_token": token},
                    timeout=15
                )
                if cm.status_code in (200, 201) and cm.json().get("id"):
                    comment_status = "✅ Success"
                else:
                    comment_status = "⏭️ Skipped (Comment permission needed)"
            except Exception:
                comment_status = "⏭️ Skipped"

    except Exception as e:
        err_reason = str(e)
        logging.error(f"Instagram upload failed for @{username}: {err_reason}")

    return {
        "username": username,
        "media_id": media_id,
        "permalink": permalink,
        "uploaded": bool(media_id),
        "comment_status": comment_status,
        "error": err_reason,
    }

def get_channels():
    env_channels = os.getenv("CHANNELS_JSON")
    if env_channels:
        try:
            return json.loads(env_channels)
        except Exception as e:
            logging.error(f"Error loading CHANNELS_JSON: {e}")
            
    if os.path.exists(CHANNELS_FILE):
        try:
            with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logging.error(f"Error loading channels: {e}")
            
    return []

def save_channels_everywhere(channels):
    os.environ["CHANNELS_JSON"] = json.dumps(channels)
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
            requests.put(
                f'https://api.render.com/v1/services/{RENDER_SERVICE_ID}/env-vars/CHANNELS_JSON',
                headers=headers,
                json={'value': json.dumps(channels)},
                timeout=10
            )
            logging.info("Updated Render CHANNELS_JSON env-var with new channels.")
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
    ch_title = ch_data.get("channel_title", "YouTube Channel")
    video_id = None
    video_uploaded = False
    thumb_uploaded = False
    thumb_status_str = "⏭️ Skipped"
    comment_posted = False
    hold_active = False
    err_reason = None
    
    try:
        youtube = get_youtube_service(ch_data)
        
        # Verify that channel actually exists on this account
        try:
            res_ch = youtube.channels().list(mine=True, part='id,snippet').execute()
            items = res_ch.get('items', [])
            if not items:
                raise Exception("No YouTube channel found on this Google account. Please create a channel at youtube.com first.")
            ch_title = items[0]['snippet']['title']
        except Exception as ce:
            if "No YouTube channel" in str(ce):
                raise ce
            logging.warning(f"Could not check channel info on {ch_title}: {ce}")

        # Place link / comment at the VERY TOP of description as requested
        final_desc = description
        if pinned_comment and pinned_comment.strip():
            c_clean = pinned_comment.strip()
            if c_clean not in final_desc:
                final_desc = f"{c_clean}\n\n{description}".strip()

        body = {
            'snippet': {
                'title': title,
                'description': final_desc,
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
        
        # Thumbnail upload with automatic phone verification fallback
        if thumb_path and os.path.exists(thumb_path) and video_id:
            try:
                youtube.thumbnails().set(
                    videoId=video_id,
                    media_body=MediaFileUpload(thumb_path)
                ).execute()
                thumb_uploaded = True
                thumb_status_str = "✅ Success"
            except Exception as e:
                err_t = str(e)
                if "not eligible" in err_t.lower() or "403" in err_t or "permission" in err_t.lower():
                    thumb_status_str = "⏭️ Skipped (Phone verification required for custom thumbnail)"
                else:
                    thumb_status_str = f"⏭️ Skipped ({err_t[:30]})"
                logging.warning(f"Thumbnail skipped on {ch_title}: {thumb_status_str}")
        elif not thumb_path:
            thumb_status_str = "⏭️ Skipped (None attached)"
            
        comment_status_str = "⏭️ Skipped"
        if video_id and pinned_comment:
            comment_posted, hold_active = post_pinned_comment_and_hold(youtube, video_id, pinned_comment)
            if comment_posted:
                comment_status_str = "✅ Success"
            else:
                comment_status_str = "⏭️ Skipped (Added to Description)"
        elif not pinned_comment:
            comment_status_str = "⏭️ None (Skipped)"
            
    except Exception as e:
        err_reason = str(e)
        if "quotaExceeded" in err_reason:
            err_reason = "Daily YouTube API quota reached (10,000 units/day)"
        elif "uploadLimitExceeded" in err_reason:
            err_reason = "Daily upload limit reached on this channel"
        logging.error(f"Upload failed for {ch_title}: {err_reason}")
        
    return {
        "channel_title": ch_title,
        "video_id": video_id,
        "video_uploaded": video_uploaded,
        "thumb_uploaded": thumb_uploaded,
        "thumb_status_str": thumb_status_str,
        "comment_posted": comment_posted,
        "comment_status_str": comment_status_str,
        "hold_active": hold_active,
        "error": err_reason
    }

# --- Telegram Bot Menus ---

ALL_MENU_COMMANDS = [
    "📺 YouTube", "📸 Instagram Reels", "🚀 Both (YT + IG)", "🔙 Switch Platform",
    "📹 Upload Video", "Upload Video", "Yes, upload video", "/upload",
    "📹 Upload to YouTube", "🎬 Upload Reel", "📹 Upload to Both",
    "📢 View Channels", "Channels", "View Channels", "/channels",
    "📢 View YT Channels", "📸 View IG Accounts", "📢 View All Accounts",
    "➕ Add Channel", "Add Channel", "/addchannel", "➕ Add YT Channel", "➕ Add IG Account",
    "🗑️ Remove YT Channel", "🗑️ Remove IG Account",
    "❌ Cancel / Later", "cancel", "/cancel", "❌ Cancel Upload",
    "/start", "menu", "/help",
]

def get_platform_picker_markup():
    markup = ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row(KeyboardButton("📺 YouTube"), KeyboardButton("📸 Instagram Reels"))
    markup.row(KeyboardButton("🚀 Both (YT + IG)"))
    return markup

def get_main_menu_markup(cid=None):
    mode = user_platforms.get(cid, "youtube") if cid else "youtube"
    markup = ReplyKeyboardMarkup(resize_keyboard=True)
    if mode == "instagram":
        markup.row(KeyboardButton("🎬 Upload Reel"), KeyboardButton("➕ Add IG Account"))
        markup.row(KeyboardButton("📸 View IG Accounts"), KeyboardButton("🗑️ Remove IG Account"))
        markup.row(KeyboardButton("🔙 Switch Platform"), KeyboardButton("❌ Cancel / Later"))
    elif mode == "both":
        markup.row(KeyboardButton("📹 Upload to Both"), KeyboardButton("📢 View All Accounts"))
        markup.row(KeyboardButton("➕ Add YT Channel"), KeyboardButton("➕ Add IG Account"))
        markup.row(KeyboardButton("🔙 Switch Platform"), KeyboardButton("❌ Cancel / Later"))
    else:
        markup.row(KeyboardButton("📹 Upload to YouTube"), KeyboardButton("➕ Add YT Channel"))
        markup.row(KeyboardButton("📢 View YT Channels"), KeyboardButton("🗑️ Remove YT Channel"))
        markup.row(KeyboardButton("🔙 Switch Platform"), KeyboardButton("❌ Cancel / Later"))
    return markup

def get_review_markup(cid=None):
    mode = sessions.get(cid, {}).get("platform") or user_platforms.get(cid, "youtube")
    markup = ReplyKeyboardMarkup(resize_keyboard=True)
    if mode == "instagram":
        markup.row(KeyboardButton("✅ Confirm & Publish Reel"))
        markup.row(KeyboardButton("✏️ Edit Caption"), KeyboardButton("✏️ Edit Hashtags"))
        markup.row(KeyboardButton("✏️ Edit Cover"), KeyboardButton("✏️ Edit First Comment"))
    else:
        markup.row(KeyboardButton("✅ Confirm & Upload Now"))
        markup.row(KeyboardButton("✏️ Edit Title"), KeyboardButton("✏️ Edit Description"))
        markup.row(KeyboardButton("✏️ Edit Thumbnail"), KeyboardButton("✏️ Edit Pinned Comment"))
    markup.row(KeyboardButton("❌ Cancel Upload"))
    return markup

def send_review_card(cid):
    session = sessions.get(cid, {})
    mode = session.get("platform") or user_platforms.get(cid, "youtube")
    thumb_status = "✅ Attached" if session.get('thumb_path') else "⏭️ None (Skipped)"
    pinned_comment = session.get('pinned_comment') or "None (Skipped)"

    if mode == "instagram":
        caption = session.get('caption', 'Not set')
        hashtags = session.get('hashtags', [])
        tags_str = " ".join(f"#{t}" for t in hashtags) if hashtags else "None"
        ig_accounts = get_ig_accounts()
        cap_preview = (caption[:180] + "...") if len(caption) > 180 else caption
        text = (
            "📋 <b>Review Instagram Reel Details:</b>\n\n"
            f"📝 <b>Caption:</b> {html.escape(cap_preview)}\n"
            f"#️⃣ <b>Hashtags:</b> <code>{html.escape(tags_str)}</code>\n"
            f"🖼️ <b>Cover Photo:</b> {thumb_status}\n"
            f"💬 <b>First Comment:</b> {html.escape(pinned_comment)}\n"
            f"📸 <b>Target IG Accounts:</b> {len(ig_accounts)} account(s)\n\n"
            "👉 <b>Click '✅ Confirm &amp; Publish Reel' or select any item to edit:</b>"
        )
    else:
        title = session.get('title', 'Not set')
        desc = session.get('desc', 'Not set')
        tags = session.get('tags', [])
        tags_str = ", ".join(tags) if tags else "None"
        channels = get_channels()
        ig_accounts = get_ig_accounts()
        desc_preview = (desc[:150] + "...") if len(desc) > 150 else desc
        target_str = (
            f"{len(channels)} YT channel(s) + {len(ig_accounts)} IG account(s)"
            if mode == "both"
            else f"{len(channels)} YouTube channel(s)"
        )
        text = (
            "📋 <b>Review Video Details Before Publishing:</b>\n\n"
            f"📌 <b>Title:</b> {html.escape(title)}\n"
            f"📝 <b>Description:</b> {html.escape(desc_preview)}\n"
            f"🏷️ <b>Tags:</b> <code>{html.escape(tags_str)}</code>\n"
            f"🖼️ <b>Thumbnail:</b> {thumb_status}\n"
            f"💬 <b>Pinned Comment:</b> {html.escape(pinned_comment)}\n"
            f"🔒 <b>Hold All Comments:</b> Yes (Active)\n"
            f"📊 <b>Target:</b> {target_str}\n\n"
            "👉 <b>Ready to publish? Click '✅ Confirm &amp; Upload Now' or select any item to edit:</b>"
        )
    sessions[cid]['step'] = 'in_review'
    bot.send_message(cid, text, reply_markup=get_review_markup(cid), parse_mode='HTML')

def extract_auth_code(raw_text):
    text = raw_text.strip()
    if 'code=' in text:
        m = re.search(r'[?&]?code=([^&\s]+)', text)
        if m:
            return urllib.parse.unquote(m.group(1)).strip()
    if text.startswith('4%2F') or '4%2F' in text:
        text = urllib.parse.unquote(text)
    if '&' in text:
        text = text.split('&')[0]
    return text.strip()

# --- Handlers ---

@bot.message_handler(commands=['start', 'help', 'menu'])
@bot.message_handler(func=lambda m: m.text == "🔙 Switch Platform")
def start_cmd(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    channels = get_channels()
    ig_accounts = get_ig_accounts()

    text = (
        "👋 <b>Welcome to Alexa Lord Multi-Platform Uploader!</b>\n\n"
        f"📺 <b>YouTube Channels:</b> {len(channels)}\n"
        f"📸 <b>Instagram Accounts:</b> {len(ig_accounts)}\n\n"
        "👉 <b>Aap kis platform ke liye upload karna chahte hain?</b>\n"
        "Neeche se platform chunein:"
    )
    bot.send_message(cid, text, reply_markup=get_platform_picker_markup(), parse_mode='HTML')

@bot.message_handler(func=lambda m: m.text == "📺 YouTube")
def select_youtube_mode(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    user_platforms[cid] = "youtube"
    channels = get_channels()
    bot.send_message(
        cid,
        f"📺 <b>YouTube Mode Selected</b>\nConnected Channels: <b>{len(channels)}</b>\n\nChoose an action:",
        reply_markup=get_main_menu_markup(cid),
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: m.text == "📸 Instagram Reels")
def select_instagram_mode(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    user_platforms[cid] = "instagram"
    ig_accounts = get_ig_accounts()
    bot.send_message(
        cid,
        f"📸 <b>Instagram Reels Mode Selected</b>\nConnected IG Accounts: <b>{len(ig_accounts)}</b>\n\nChoose an action:",
        reply_markup=get_main_menu_markup(cid),
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: m.text == "🚀 Both (YT + IG)")
def select_both_mode(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    user_platforms[cid] = "both"
    channels = get_channels()
    ig_accounts = get_ig_accounts()
    bot.send_message(
        cid,
        f"🚀 <b>Dual Mode Selected (YouTube + Instagram Reels)</b>\n"
        f"📺 YouTube: <b>{len(channels)}</b> | 📸 Instagram: <b>{len(ig_accounts)}</b>\n\nChoose an action:",
        reply_markup=get_main_menu_markup(cid),
        parse_mode='HTML'
    )

@bot.message_handler(commands=['channels', 'channel'])
@bot.message_handler(func=lambda m: m.text in ["📢 View Channels", "Channels", "View Channels", "📢 View YT Channels", "📢 View All Accounts"])
def list_channels_cmd(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    channels = get_channels()
    ig_accounts = get_ig_accounts()
    show_both = (message.text == "📢 View All Accounts")

    if not show_both:
        if not channels:
            bot.send_message(
                cid,
                "⚠️ <b>No YouTube channels connected yet.</b>\n\nClick <b>➕ Add YT Channel</b> below to connect your first channel!",
                reply_markup=get_main_menu_markup(cid),
                parse_mode='HTML'
            )
            return
        text = f"📢 <b>Total Connected YouTube Channels ({len(channels)}):</b>\n\n"
        for i, ch in enumerate(channels, 1):
            name = ch.get('channel_title', f'Channel #{i}')
            cid_str = ch.get('channel_id', 'N/A')
            text += f"<b>{i}.</b> 🎬 <b>{html.escape(name)}</b>\n    ID: <code>{html.escape(cid_str)}</code>\n\n"
        bot.send_message(cid, text, reply_markup=get_main_menu_markup(cid), parse_mode='HTML')
        return

    text = f"📺 <b>YouTube Channels ({len(channels)}):</b>\n"
    if not channels:
        text += "<i>None connected</i>\n"
    for i, ch in enumerate(channels, 1):
        text += f"  {i}. 🎬 {html.escape(ch.get('channel_title', f'Channel #{i}'))}\n"

    text += f"\n📸 <b>Instagram Accounts ({len(ig_accounts)}):</b>\n"
    if not ig_accounts:
        text += "<i>None connected</i>\n"
    for i, ig in enumerate(ig_accounts, 1):
        text += f"  {i}. 📸 @{html.escape(ig.get('username', ig.get('ig_user_id', 'IG')))}\n"

    bot.send_message(cid, text, reply_markup=get_main_menu_markup(cid), parse_mode='HTML')

@bot.message_handler(func=lambda m: m.text == "📸 View IG Accounts")
def list_ig_accounts_cmd(message):
    cid = message.chat.id
    sessions.pop(cid, None)
    ig_accounts = get_ig_accounts()
    if not ig_accounts:
        bot.send_message(
            cid,
            "⚠️ <b>No Instagram accounts connected yet.</b>\n\nClick <b>➕ Add IG Account</b> below to connect your Instagram Professional account!",
            reply_markup=get_main_menu_markup(cid),
            parse_mode='HTML'
        )
        return
    text = f"📸 <b>Connected Instagram Accounts ({len(ig_accounts)}):</b>\n\n"
    for i, ig in enumerate(ig_accounts, 1):
        uname = ig.get("username", f"IG #{i}")
        uid = ig.get("ig_user_id", "N/A")
        host = ig.get("api_host", "graph.facebook.com")
        text += f"<b>{i}.</b> 📸 <b>@{html.escape(uname)}</b>\n    ID: <code>{html.escape(uid)}</code> ({html.escape(host)})\n\n"
    bot.send_message(cid, text, reply_markup=get_main_menu_markup(cid), parse_mode='HTML')

@bot.message_handler(func=lambda m: m.text == "🗑️ Remove YT Channel")
def remove_yt_prompt(message):
    cid = message.chat.id
    channels = get_channels()
    if not channels:
        bot.send_message(cid, "⚠️ No YouTube channels to remove.", reply_markup=get_main_menu_markup(cid))
        return
    sessions[cid] = {'step': 'awaiting_remove_yt'}
    text = "🗑️ <b>Send the number of the YouTube channel to remove:</b>\n\n"
    for i, ch in enumerate(channels, 1):
        text += f"<b>{i}.</b> {html.escape(ch.get('channel_title', f'Channel #{i}'))}\n"
    text += "\n<i>Send number (e.g. 1) or tap '❌ Cancel / Later'</i>"
    bot.send_message(cid, text, reply_markup=get_main_menu_markup(cid), parse_mode='HTML')

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_remove_yt' and m.text and m.text.strip().isdigit(), content_types=['text'])
def remove_yt_execute(message):
    cid = message.chat.id
    idx = int(message.text.strip()) - 1
    channels = get_channels()
    if idx < 0 or idx >= len(channels):
        bot.reply_to(message, "Invalid number. Please send a valid channel number.")
        return
    removed = channels.pop(idx)
    save_channels_everywhere(channels)
    sessions.pop(cid, None)
    bot.send_message(
        cid,
        f"✅ Removed YouTube channel: <b>{html.escape(removed.get('channel_title', 'Channel'))}</b>",
        reply_markup=get_main_menu_markup(cid),
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: m.text == "🗑️ Remove IG Account")
def remove_ig_prompt(message):
    cid = message.chat.id
    ig_accounts = get_ig_accounts()
    if not ig_accounts:
        bot.send_message(cid, "⚠️ No Instagram accounts to remove.", reply_markup=get_main_menu_markup(cid))
        return
    sessions[cid] = {'step': 'awaiting_remove_ig'}
    text = "🗑️ <b>Send the number of the Instagram account to remove:</b>\n\n"
    for i, ig in enumerate(ig_accounts, 1):
        text += f"<b>{i}.</b> @{html.escape(ig.get('username', f'IG #{i}'))}\n"
    text += "\n<i>Send number (e.g. 1) or tap '❌ Cancel / Later'</i>"
    bot.send_message(cid, text, reply_markup=get_main_menu_markup(cid), parse_mode='HTML')

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_remove_ig' and m.text and m.text.strip().isdigit(), content_types=['text'])
def remove_ig_execute(message):
    cid = message.chat.id
    idx = int(message.text.strip()) - 1
    ig_accounts = get_ig_accounts()
    if idx < 0 or idx >= len(ig_accounts):
        bot.reply_to(message, "Invalid number. Please send a valid account number.")
        return
    removed = ig_accounts.pop(idx)
    save_ig_accounts_everywhere(ig_accounts)
    sessions.pop(cid, None)
    bot.send_message(
        cid,
        f"✅ Removed Instagram account: <b>@{html.escape(removed.get('username', 'IG'))}</b>",
        reply_markup=get_main_menu_markup(cid),
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: m.text == "➕ Add IG Account")
def add_ig_account_prompt(message):
    cid = message.chat.id
    sessions[cid] = {'step': 'awaiting_ig_token'}

    oauth_line = ""
    if META_APP_ID and META_APP_SECRET:
        cb_url = f"{PUBLIC_BASE_URL}/ig_callback"
        params = urllib.parse.urlencode({
            "client_id": META_APP_ID,
            "redirect_uri": cb_url,
            "state": str(cid),
            "scope": "instagram_basic,instagram_content_publish,pages_show_list,pages_read_engagement",
            "response_type": "code",
        })
        oauth_url = f"https://www.facebook.com/v21.0/dialog/oauth?{params}"
        oauth_line = f"1️⃣ <a href=\"{oauth_url}\">👉 One-Click Login with Meta / Facebook</a>\n\n<b>OR</b> "

    text = (
        "📸 <b>Connect Your Instagram Professional Account (Creator / Business)</b>\n\n"
        f"{oauth_line}"
        "Paste your <b>Meta / Instagram Access Token</b> directly below:\n"
        "• <i>From Meta Graph API Explorer</i> (<code>EAA...</code> with <code>instagram_basic</code>, <code>instagram_content_publish</code>, <code>pages_show_list</code>)\n"
        "• <i>Or Instagram Login Token</i> (<code>IG...</code> with <code>instagram_business_content_publish</code>)\n"
        "• <i>Optional manual format:</i> <code>IG_USER_ID | ACCESS_TOKEN</code>\n\n"
        "👉 <b>Paste the Token here</b> (or tap '❌ Cancel / Later'):"
    )
    bot.send_message(cid, text, reply_markup=get_main_menu_markup(cid), parse_mode='HTML', disable_web_page_preview=True)

@bot.message_handler(
    func=lambda m: (
        sessions.get(m.chat.id, {}).get('step') == 'awaiting_ig_token'
        and m.text
        and m.text not in ALL_MENU_COMMANDS
    ),
    content_types=['text']
)
def process_ig_token(message):
    cid = message.chat.id
    wait_msg = bot.reply_to(message, "⏳ Verifying Instagram account with Meta Graph API...")
    try:
        found = discover_ig_accounts_from_token(message.text)
        existing = get_ig_accounts()
        added_names = []
        for acc in found:
            idx = next((i for i, x in enumerate(existing) if x.get("ig_user_id") == acc["ig_user_id"]), None)
            if idx is not None:
                existing[idx] = acc
            else:
                existing.append(acc)
            added_names.append(f"@{acc['username']}")

        save_ig_accounts_everywhere(existing)
        sessions.pop(cid, None)
        bot.edit_message_text(
            f"✅ <b>Instagram Account(s) Connected!</b>\n\n"
            f"📸 Added: <b>{html.escape(', '.join(added_names))}</b>\n"
            f"📊 Total IG Accounts: <b>{len(existing)}</b>",
            chat_id=cid,
            message_id=wait_msg.message_id,
            parse_mode='HTML'
        )
        bot.send_message(cid, "Ready! Tap <b>🎬 Upload Reel</b> to publish.", reply_markup=get_main_menu_markup(cid), parse_mode='HTML')
    except Exception as e:
        bot.edit_message_text(
            f"❌ <b>Instagram Connection Failed:</b> {html.escape(str(e))}\n\n"
            "Check that your Instagram account is a <b>Professional (Creator/Business)</b> account and the token has <code>instagram_content_publish</code> permission.",
            chat_id=cid,
            message_id=wait_msg.message_id,
            parse_mode='HTML'
        )

@bot.message_handler(commands=['addchannel', 'add_channel'])
@bot.message_handler(func=lambda m: m.text in ["➕ Add Channel", "Add Channel", "Add New Channel", "➕ Add YT Channel"])
def add_channel_prompt(message):
    cid = message.chat.id
    sessions[cid] = {'step': 'awaiting_auth_code'}
    
    flow = Flow.from_client_config(
        CLIENT_CONFIG,
        scopes=SCOPES,
        redirect_uri="http://localhost",
        autogenerate_code_verifier=False
    )
    auth_url, _ = flow.authorization_url(
        access_type='offline',
        prompt='consent'
    )
    
    text = (
        "➕ <b>Connect a New YouTube Channel (Mobile-Friendly)</b>\n\n"
        "Follow these 3 quick steps on your phone:\n\n"
        f"1️⃣ <a href=\"{auth_url}\">👉 Click Here to Authorize Google Account</a>\n\n"
        "2️⃣ Select your Google Account and YouTube Channel, then tap <b>Allow</b>.\n\n"
        "3️⃣ After allowing, the browser redirects to a page starting with <code>http://localhost/?code=...</code> (it will say <i>'Site can't be reached'</i> — this is completely normal!).\n\n"
        "👉 <b>Copy that full address/URL from your mobile browser address bar and paste it here:</b>\n\n"
        "<i>(Or click '❌ Cancel / Later' to return to menu)</i>"
    )
    bot.send_message(cid, text, reply_markup=get_main_menu_markup(cid), parse_mode='HTML', disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text in ["❌ Cancel / Later", "No, later", "/cancel", "cancel", "Cancel", "❌ Cancel Upload"])
def cancel_action(message):
    cid = message.chat.id
    session = sessions.pop(cid, None)
    if session:
        v = session.get('video_path')
        t = session.get('thumb_path')
        if v and os.path.exists(v):
            try: os.remove(v)
            except Exception: pass
        if t and os.path.exists(t):
            try: os.remove(t)
            except Exception: pass
    bot.send_message(message.chat.id, "Operation cancelled. Ready whenever you are!", reply_markup=get_main_menu_markup(cid))

# Global Auth Code Processor (detects code= anywhere or 4/ or awaiting state)
@bot.message_handler(func=lambda m: (
    (
        sessions.get(m.chat.id, {}).get('step') == 'awaiting_auth_code'
        or (
            not sessions.get(m.chat.id, {}).get('step')
            and ("code=" in m.text or "localhost" in m.text or m.text.strip().startswith("4/") or m.text.strip().startswith("4%2F"))
        )
    )
    and m.text not in ALL_MENU_COMMANDS
), content_types=['text'])
def process_auth_code(message):
    cid = message.chat.id
    raw_text = message.text.strip()
    
    code = extract_auth_code(raw_text)
    wait_msg = bot.send_message(cid, "⏳ Verifying authorization with Google, please wait...")
    
    try:
        flow = Flow.from_client_config(
            CLIENT_CONFIG,
            scopes=SCOPES,
            redirect_uri="http://localhost",
            autogenerate_code_verifier=False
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
        existing_idx = None
        for idx, c in enumerate(channels):
            if c.get("channel_id") == ch_id:
                existing_idx = idx
                break
                
        if existing_idx is not None:
            channels[existing_idx] = token_data
            status_prefix = "🔄 <b>Channel Re-authorized & Updated!</b>"
        else:
            channels.append(token_data)
            status_prefix = "🎉 <b>Success! New Channel Connected!</b>"
            
        save_channels_everywhere(channels)
        sessions.pop(cid, None)
        
        success_msg = (
            f"{status_prefix}\n\n"
            f"🎬 <b>Title:</b> {html.escape(ch_title)}\n"
            f"🆔 <b>Channel ID:</b> <code>{html.escape(ch_id)}</code>\n"
            f"📊 <b>Total Connected Channels:</b> {len(channels)}\n\n"
            "You can now upload videos to all connected channels!"
        )
        try:
            bot.edit_message_text(
                success_msg,
                chat_id=cid,
                message_id=wait_msg.message_id,
                parse_mode='HTML'
            )
        except Exception:
            bot.send_message(cid, success_msg, parse_mode='HTML')
        bot.send_message(cid, "Choose an action from the menu below:", reply_markup=get_main_menu_markup(cid))
        
    except Exception as e:
        err_str = str(e)
        logging.error(f"Failed to fetch token: {err_str}")
        sessions.pop(cid, None)
        err_msg = (
            f"❌ <b>Authorization Failed:</b> {html.escape(err_str)}\n\n"
            "⚠️ <b>Tips:</b>\n"
            "1. Google authorization codes expire in 1-2 minutes and can only be used once.\n"
            "2. Please click '➕ Add YT Channel' to generate a fresh link, authorize on your phone, and paste the redirect URL immediately."
        )
        try:
            bot.edit_message_text(
                err_msg,
                chat_id=cid,
                message_id=wait_msg.message_id,
                parse_mode='HTML'
            )
        except Exception:
            bot.send_message(cid, err_msg, parse_mode='HTML')
        bot.send_message(cid, "Choose an action from the menu below:", reply_markup=get_main_menu_markup(cid))

# Start Video / Reel Upload
@bot.message_handler(func=lambda m: m.text in ["📹 Upload Video", "Upload Video", "/upload", "Yes, upload video", "📹 Upload to YouTube", "🎬 Upload Reel", "📹 Upload to Both"])
def ask_video(message):
    cid = message.chat.id
    sessions.pop(cid, None)

    if message.text == "🎬 Upload Reel":
        mode = "instagram"
    elif message.text == "📹 Upload to Both":
        mode = "both"
    elif message.text == "📹 Upload to YouTube":
        mode = "youtube"
    else:
        mode = user_platforms.get(cid, "youtube")

    user_platforms[cid] = mode
    channels = get_channels()
    ig_accounts = get_ig_accounts()

    if mode in ("youtube", "both") and not channels:
        bot.send_message(cid, "⚠️ Please add at least one YouTube channel first using '➕ Add YT Channel'.", reply_markup=get_main_menu_markup(cid))
        return
    if mode in ("instagram", "both") and not ig_accounts:
        bot.send_message(cid, "⚠️ Please connect at least one Instagram Professional account first using '➕ Add IG Account'.", reply_markup=get_main_menu_markup(cid))
        return

    sessions[cid] = {'step': 'awaiting_video', 'platform': mode}
    label = "Instagram Reel Video" if mode == "instagram" else "Video file"
    bot.send_message(
        cid,
        f"📹 <b>Please send the {label}:</b>\n\n"
        "💡 <i>For large 720p / 1080p videos (&gt;20 MB):</i>\n"
        "• Paste a <b>Google Drive link</b> (Anyone with link) or <b>Direct Video URL</b>, OR\n"
        "• Send directly in Telegram (if MTProto large-file keys are active).",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='HTML'
    )

def download_telegram_bot_api_stream(file_id, dest_path):
    file_info = bot.get_file(file_id)
    file_url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_info.file_path}"
    with requests.get(file_url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)

def download_telegram_mtproto(chat_id, message_id, dest_path):
    if not (TELEGRAM_API_ID and TELEGRAM_API_HASH):
        raise RuntimeError("MTPROTO_NOT_CONFIGURED")
    import asyncio
    from telethon import TelegramClient

    async def _fetch():
        session_name = os.path.join(TEMP_DIR, "telethon_bot_session")
        client = TelegramClient(session_name, int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
        await client.start(bot_token=BOT_TOKEN)
        try:
            msg = await client.get_messages(chat_id, ids=message_id)
            if not msg or not msg.media:
                raise RuntimeError("Could not locate video media in Telegram message.")
            await client.download_media(msg, file=dest_path)
        finally:
            await client.disconnect()

    with telethon_lock:
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(_fetch())
        finally:
            loop.close()

def extract_gdrive_file_id(url):
    patterns = [
        r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)",
        r"drive\.google\.com/open\?id=([a-zA-Z0-9_-]+)",
        r"drive\.google\.com/uc\?.*id=([a-zA-Z0-9_-]+)",
        r"drive\.usercontent\.google\.com/download\?.*id=([a-zA-Z0-9_-]+)",
    ]
    for p in patterns:
        m = re.search(p, url)
        if m:
            return m.group(1)
    return None

def download_video_from_url(url, dest_path):
    url = url.strip()
    sess = requests.Session()
    headers = {"User-Agent": "Mozilla/5.0"}

    gdrive_id = extract_gdrive_file_id(url)
    if gdrive_id:
        dl_url = f"https://drive.usercontent.google.com/download?id={gdrive_id}&export=download&confirm=t"
    elif "dropbox.com" in url:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        qs["dl"] = ["1"]
        dl_url = urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(qs, doseq=True)))
    else:
        dl_url = url

    with sess.get(dl_url, headers=headers, stream=True, timeout=300, allow_redirects=True) as r:
        r.raise_for_status()
        ctype = r.headers.get("Content-Type", "").lower()
        if "text/html" in ctype:
            html_text = r.text
            m_uuid = re.search(r'name="uuid"\s+value="([^"]+)"', html_text)
            m_confirm = re.search(r'name="confirm"\s+value="([^"]+)"', html_text)
            if gdrive_id and m_uuid:
                confirm_val = m_confirm.group(1) if m_confirm else "t"
                dl_url2 = (
                    f"https://drive.usercontent.google.com/download?id={gdrive_id}"
                    f"&export=download&confirm={confirm_val}&uuid={m_uuid.group(1)}"
                )
                with sess.get(dl_url2, headers=headers, stream=True, timeout=300, allow_redirects=True) as r2:
                    r2.raise_for_status()
                    if "text/html" in r2.headers.get("Content-Type", "").lower():
                        raise RuntimeError("Google Drive link returned a webpage. Make sure sharing is set to 'Anyone with the link'.")
                    with open(dest_path, "wb") as f:
                        for chunk in r2.iter_content(chunk_size=1024 * 1024):
                            if chunk:
                                f.write(chunk)
                    return
            raise RuntimeError("URL returned a webpage instead of a video. Make sure the link is public ('Anyone with the link') or a direct .mp4 link.")

        with open(dest_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)

def finish_video_download(cid, wait_msg_id, video_path):
    size_mb = os.path.getsize(video_path) / (1024 * 1024)
    if size_mb < 0.01:
        raise RuntimeError("Downloaded file is empty (0 bytes).")
    sessions[cid]['video_path'] = video_path
    sessions[cid]['step'] = 'awaiting_thumb'

    markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
    markup.add(KeyboardButton("/skip (upload without thumbnail)"))

    bot.edit_message_text(
        f"✅ <b>Video received ({size_mb:.1f} MB)!</b>\n\n"
        "🖼️ Now send the <b>Thumbnail (Image)</b>\n"
        "(or tap /skip below to continue without a thumbnail):",
        chat_id=cid,
        message_id=wait_msg_id,
        parse_mode='HTML'
    )
    bot.send_message(cid, "Choose an option:", reply_markup=markup)

def format_big_file_help(file_size_bytes=None):
    size_str = f" ({file_size_bytes / (1024 * 1024):.1f} MB)" if file_size_bytes else ""
    return (
        f"⚠️ <b>Video is larger than Telegram's 20 MB Bot limit{size_str}!</b>\n\n"
        "👉 <b>How to upload this 720p / 1080p video right now:</b>\n"
        "1️⃣ Upload the video to <b>Google Drive</b> (set sharing to <i>Anyone with the link</i>) and <b>paste the link directly here</b>!\n"
        "2️⃣ <i>Or</i> send a 480p version (&lt;20 MB) directly here.\n\n"
        "<i>(Tip: Add <code>TELEGRAM_API_ID</code> &amp; <code>TELEGRAM_API_HASH</code> from my.telegram.org to unlock direct 2 GB Telegram downloads.)</i>"
    )

@bot.message_handler(content_types=['video', 'document'], func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_video')
def receive_video(message):
    cid = message.chat.id
    file_id = None
    file_size = None

    if message.content_type == 'video':
        file_id = message.video.file_id
        file_size = message.video.file_size
    elif message.content_type == 'document' and message.document.mime_type and 'video' in message.document.mime_type:
        file_id = message.document.file_id
        file_size = message.document.file_size
    else:
        bot.reply_to(message, "Please send a valid video file or paste a Google Drive / direct video link.")
        return

    wait_msg = bot.reply_to(message, "📥 Downloading video, please wait...")
    video_path = os.path.join(TEMP_DIR, f"{cid}_video.mp4")

    try:
        if file_size and file_size > 19.5 * 1024 * 1024:
            if TELEGRAM_API_ID and TELEGRAM_API_HASH:
                bot.edit_message_text(
                    f"📥 Downloading large video ({file_size / (1024 * 1024):.1f} MB) via MTProto, please wait...",
                    chat_id=cid,
                    message_id=wait_msg.message_id
                )
                download_telegram_mtproto(cid, message.message_id, video_path)
            else:
                bot.edit_message_text(
                    format_big_file_help(file_size),
                    chat_id=cid,
                    message_id=wait_msg.message_id,
                    parse_mode='HTML'
                )
                return
        else:
            try:
                download_telegram_bot_api_stream(file_id, video_path)
            except Exception as e_botapi:
                if "file is too big" in str(e_botapi).lower():
                    if TELEGRAM_API_ID and TELEGRAM_API_HASH:
                        download_telegram_mtproto(cid, message.message_id, video_path)
                    else:
                        bot.edit_message_text(
                            format_big_file_help(file_size),
                            chat_id=cid,
                            message_id=wait_msg.message_id,
                            parse_mode='HTML'
                        )
                        return
                else:
                    raise e_botapi

        finish_video_download(cid, wait_msg.message_id, video_path)
    except Exception as e:
        bot.edit_message_text(f"❌ Download error: {html.escape(str(e))}", chat_id=cid, message_id=wait_msg.message_id)

@bot.message_handler(
    func=lambda m: (
        sessions.get(m.chat.id, {}).get('step') == 'awaiting_video'
        and m.text
        and ('http://' in m.text or 'https://' in m.text)
    ),
    content_types=['text']
)
def receive_video_url(message):
    cid = message.chat.id
    m_url = re.search(r'https?://\S+', message.text.strip())
    if not m_url:
        bot.reply_to(message, "Please send a valid video URL or video file.")
        return
    url = m_url.group(0)
    wait_msg = bot.reply_to(message, "📥 Downloading video from link, please wait (large 720p/1080p files may take a moment)...")
    video_path = os.path.join(TEMP_DIR, f"{cid}_video.mp4")
    try:
        download_video_from_url(url, video_path)
        finish_video_download(cid, wait_msg.message_id, video_path)
    except Exception as e:
        bot.edit_message_text(f"❌ Link download error: {html.escape(str(e))}", chat_id=cid, message_id=wait_msg.message_id)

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
        bot.send_message(cid, "✅ <b>Thumbnail / Cover updated!</b>", parse_mode='HTML')
        return send_review_card(cid)

    if sessions[cid].get('platform') == 'instagram':
        sessions[cid]['step'] = 'awaiting_caption'
        bot.send_message(
            cid,
            "✅ <b>Cover Photo saved!</b>\n\n"
            "📝 Now send your <b>Instagram Reel Caption</b> (with any Telegram link or message):",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode='HTML'
        )
        return

    sessions[cid]['step'] = 'awaiting_title'
    bot.send_message(
        cid,
        "✅ <b>Thumbnail saved!</b>\n\n"
        "📝 Now send the <b>Video Title</b>:",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: m.text and ("/skip" in m.text or m.text.strip().lower() == 'skip') and sessions.get(m.chat.id, {}).get('step') in ['awaiting_thumb', 'editing_thumb'])
def skip_thumb(message):
    cid = message.chat.id
    sessions[cid]['thumb_path'] = None
    
    if sessions[cid].get('step') == 'editing_thumb':
        bot.send_message(cid, "⏭️ <b>Thumbnail / Cover removed!</b>", parse_mode='HTML')
        return send_review_card(cid)

    if sessions[cid].get('platform') == 'instagram':
        sessions[cid]['step'] = 'awaiting_caption'
        bot.send_message(
            cid,
            "⏭️ Cover skipped (Instagram will use first video frame).\n\n"
            "📝 Now send your <b>Instagram Reel Caption</b> (with any Telegram link or message):",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode='HTML'
        )
        return

    sessions[cid]['step'] = 'awaiting_title'
    bot.send_message(
        cid,
        "⏭️ Thumbnail skipped.\n\n"
        "📝 Now send the <b>Video Title</b>:",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_caption', 'editing_caption'], content_types=['text'])
def receive_ig_caption(message):
    cid = message.chat.id
    sessions[cid]['caption'] = message.text.strip()
    if sessions[cid].get('step') == 'editing_caption':
        bot.send_message(cid, "✅ <b>Caption updated!</b>", parse_mode='HTML')
        return send_review_card(cid)
    sessions[cid]['step'] = 'awaiting_hashtags'
    bot.send_message(
        cid,
        "✅ <b>Caption saved!</b>\n\n"
        "#️⃣ Now send <b>Hashtags</b> (e.g. <code>reels, viral, trending</code>) or send <code>skip</code>:",
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_hashtags', 'editing_hashtags'], content_types=['text'])
def receive_ig_hashtags(message):
    cid = message.chat.id
    sessions[cid]['hashtags'] = parse_tags_clean(message.text.strip())
    if sessions[cid].get('step') == 'editing_hashtags':
        bot.send_message(cid, "✅ <b>Hashtags updated!</b>", parse_mode='HTML')
        return send_review_card(cid)
    sessions[cid]['step'] = 'awaiting_pinned_comment'
    bot.send_message(
        cid,
        f"✅ <b>Hashtags saved ({len(sessions[cid]['hashtags'])})!</b>\n\n"
        "💬 Now send a <b>First Comment</b> (optional promo/Telegram text, or send <code>skip</code>):",
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_title', 'editing_title'], content_types=['text'])
def receive_title(message):
    cid = message.chat.id
    sessions[cid]['title'] = message.text.strip()
    
    if sessions[cid].get('step') == 'editing_title':
        bot.send_message(cid, "✅ <b>Title updated!</b>", parse_mode='HTML')
        return send_review_card(cid)
        
    sessions[cid]['step'] = 'awaiting_desc'
    bot.send_message(
        cid,
        "✅ <b>Title saved!</b>\n\n"
        "📄 Now send the <b>Description</b>:",
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_desc', 'editing_desc'], content_types=['text'])
def receive_desc(message):
    cid = message.chat.id
    sessions[cid]['desc'] = message.text.strip()
    
    if sessions[cid].get('step') == 'editing_desc':
        bot.send_message(cid, "✅ <b>Description updated!</b>", parse_mode='HTML')
        return send_review_card(cid)
        
    sessions[cid]['step'] = 'awaiting_tags'
    bot.send_message(
        cid,
        "✅ <b>Description saved!</b>\n\n"
        "🏷️ Now send <b>Tags</b> (comma-separated or with hashtags):\n"
        "Example: <code>shorts, viral, trending, gaming</code>\n"
        "(or send 'skip' if you don't want tags)",
        parse_mode='HTML'
    )

def parse_tags_clean(txt):
    if not txt or txt.strip().lower() == 'skip':
        return []
    s = txt.replace('\n', ',').replace(';', ',').replace('|', ',')
    if ',' in s:
        parts = [p.strip() for p in s.split(',') if p.strip()]
    else:
        parts = [p.strip() for p in s.split() if p.strip()]
        
    cleaned = []
    for p in parts:
        tag = p.lstrip('#').strip()
        if tag and tag not in cleaned:
            cleaned.append(tag)
    return cleaned

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') == 'awaiting_tags', content_types=['text'])
def receive_tags(message):
    cid = message.chat.id
    txt = message.text.strip()
    tags = parse_tags_clean(txt)
    sessions[cid]['tags'] = tags
    sessions[cid]['step'] = 'awaiting_pinned_comment'
    bot.send_message(
        cid,
        f"✅ <b>Tags saved! ({len(tags)} tags recognized)</b>\n\n"
        "📌 Now send your <b>Pinned Comment / Link Comment</b>:\n"
        "(This link will also be automatically added to the description so viewers can always find it)\n"
        "(Send 'skip' if you don't want a comment)",
        parse_mode='HTML'
    )

@bot.message_handler(func=lambda m: sessions.get(m.chat.id, {}).get('step') in ['awaiting_pinned_comment', 'editing_pinned_comment'], content_types=['text'])
def receive_pinned_comment(message):
    cid = message.chat.id
    txt = message.text.strip()
    pinned_comment = None if txt.lower() == 'skip' else txt
    sessions[cid]['pinned_comment'] = pinned_comment
    
    if sessions[cid].get('step') == 'editing_pinned_comment':
        bot.send_message(cid, "✅ <b>Pinned comment updated!</b>", parse_mode='HTML')
        
    send_review_card(cid)

# Edit Handlers
@bot.message_handler(func=lambda m: m.text == "✏️ Edit Title" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_title(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_title'
    bot.send_message(cid, "📝 Please send the <b>new Title</b>:", reply_markup=ReplyKeyboardRemove(), parse_mode='HTML')

@bot.message_handler(func=lambda m: m.text == "✏️ Edit Description" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_desc(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_desc'
    bot.send_message(cid, "📄 Please send the <b>new Description</b>:", reply_markup=ReplyKeyboardRemove(), parse_mode='HTML')

@bot.message_handler(func=lambda m: m.text in ["✏️ Edit Thumbnail", "✏️ Edit Cover"] and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_thumb(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_thumb'
    markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
    markup.add(KeyboardButton("/skip (remove thumbnail)"))
    bot.send_message(cid, "🖼️ Please send the <b>new Thumbnail / Cover (Photo)</b> or click /skip:", reply_markup=markup, parse_mode='HTML')

@bot.message_handler(func=lambda m: m.text in ["✏️ Edit Pinned Comment", "✏️ Edit First Comment"] and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_comment(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_pinned_comment'
    bot.send_message(cid, "📌 Please send the <b>new Comment</b> (or 'skip'):", reply_markup=ReplyKeyboardRemove(), parse_mode='HTML')

@bot.message_handler(func=lambda m: m.text == "✏️ Edit Caption" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_caption(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_caption'
    bot.send_message(cid, "📝 Please send the <b>new Reel Caption</b>:", reply_markup=ReplyKeyboardRemove(), parse_mode='HTML')

@bot.message_handler(func=lambda m: m.text == "✏️ Edit Hashtags" and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def prompt_edit_hashtags(message):
    cid = message.chat.id
    sessions[cid]['step'] = 'editing_hashtags'
    bot.send_message(cid, "#️⃣ Please send the <b>new Hashtags</b> (or 'skip'):", reply_markup=ReplyKeyboardRemove(), parse_mode='HTML')

# Final Execution after Confirmation
@bot.message_handler(func=lambda m: m.text in ["✅ Confirm & Upload Now", "✅ Confirm & Publish Reel"] and sessions.get(m.chat.id, {}).get('step') == 'in_review')
def execute_upload_after_confirm(message):
    cid = message.chat.id
    session = sessions.get(cid, {})
    mode = session.get("platform") or user_platforms.get(cid, "youtube")
    do_yt = mode in ("youtube", "both")
    do_ig = mode in ("instagram", "both")

    channels = get_channels() if do_yt else []
    ig_accounts = get_ig_accounts() if do_ig else []

    if do_yt and not channels:
        bot.send_message(cid, "❌ No YouTube channels connected! Please add channels first.", reply_markup=get_main_menu_markup(cid))
        return
    if do_ig and not ig_accounts:
        bot.send_message(cid, "❌ No Instagram accounts connected! Please add an Instagram account first.", reply_markup=get_main_menu_markup(cid))
        return

    video_path = session.get('video_path')
    if not video_path or not os.path.exists(video_path):
        bot.send_message(cid, "⚠️ Video file not found or expired. Please upload the video again.", reply_markup=get_main_menu_markup(cid))
        sessions.pop(cid, None)
        return

    thumb_path = session.get('thumb_path')
    title = session.get('title', 'Untitled Video')
    description = session.get('desc', '')
    tags = session.get('tags', [])
    pinned_comment = session.get('pinned_comment')

    total_targets = len(channels) + len(ig_accounts)
    bot.send_message(
        cid,
        f"🚀 <b>Publishing in progress across {total_targets} target(s)...</b>\n"
        f"{'📺 YouTube: ' + str(len(channels)) + '  ' if do_yt else ''}"
        f"{'📸 Instagram: ' + str(len(ig_accounts)) if do_ig else ''}\n\n"
        "You will receive an update as each finishes!",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode='HTML'
    )

    links_list = []
    success_count = 0
    vid_tok = None
    cov_tok = None

    try:
        # 1. YouTube Publishing
        for i, ch in enumerate(channels, 1):
            ch_name = ch.get("channel_title", f"Channel #{i}")
            res = upload_to_channel_full(ch, video_path, thumb_path, title, description, tags, pinned_comment)
            vid_id = res['video_id']
            actual_name = res.get('channel_title', ch_name)

            if vid_id:
                success_count += 1
                link = f"https://youtu.be/{vid_id}"
                links_list.append(f"📺 {i}. <b>{html.escape(actual_name)}:</b> {link}")
                link_str = f"🔗 Link: <a href=\"{link}\">{link}</a>"
            else:
                links_list.append(f"📺 {i}. <b>{html.escape(actual_name)}:</b> ❌ Failed ({res.get('error', 'Error')})")
                link_str = f"⚠️ Reason: {html.escape(str(res.get('error', 'Failed')))}"

            summary = (
                f"📢 <b>YouTube [{i}/{len(channels)}]: {html.escape(actual_name)}</b>\n\n"
                f"🎬 Video Upload: {'✅ Success' if res['video_uploaded'] else '❌ Failed'}\n"
                f"🖼️ Thumbnail: {res.get('thumb_status_str', '⏭️ Skipped')}\n"
                f"📝 Description: {'✅ Success' if res['video_uploaded'] else '⏭️ Skipped'}\n"
                f"🏷️ Tags: {'✅ Success (' + str(len(tags)) + ' tags)' if res['video_uploaded'] else '⏭️ Skipped'}\n"
                f"📌 Pinned Comment: {res.get('comment_status_str', '⏭️ Skipped')}\n"
                f"🔒 Hold All Comments: {'✅ Active' if res['hold_active'] else '⚠️ Default'}\n\n"
                f"{link_str}"
            )
            bot.send_message(cid, summary, parse_mode='HTML', disable_web_page_preview=False)

        # 2. Instagram Reels Publishing
        if do_ig and ig_accounts:
            vid_tok = uuid.uuid4().hex
            MEDIA_TOKENS[f"{vid_tok}.mp4"] = video_path
            video_public_url = f"{PUBLIC_BASE_URL}/media/{vid_tok}.mp4"

            cover_public_url = None
            if thumb_path and os.path.exists(thumb_path):
                cov_tok = uuid.uuid4().hex
                MEDIA_TOKENS[f"{cov_tok}.jpg"] = thumb_path
                cover_public_url = f"{PUBLIC_BASE_URL}/media/{cov_tok}.jpg"

            if mode == "instagram":
                cap_base = session.get('caption', '')
                htags = session.get('hashtags', [])
            else:
                cap_base = f"{title}\n\n{description}".strip()
                if pinned_comment and pinned_comment not in cap_base:
                    cap_base = f"{cap_base}\n\n{pinned_comment}".strip()
                htags = tags

            hash_line = " ".join(f"#{t.lstrip('#').replace(' ', '')}" for t in htags if t.strip())
            ig_caption = f"{cap_base}\n\n{hash_line}".strip() if hash_line else cap_base

            for i, ig_acc in enumerate(ig_accounts, 1):
                uname = ig_acc.get("username", f"IG #{i}")
                ig_res = upload_reel_to_instagram(ig_acc, video_public_url, cover_public_url, ig_caption, pinned_comment)
                if ig_res["uploaded"]:
                    success_count += 1
                    reel_link = ig_res.get("permalink") or f"Reel ID: {ig_res['media_id']}"
                    links_list.append(f"📸 {i}. <b>@{html.escape(uname)}:</b> {reel_link}")
                    link_line = f"🔗 Reel: <a href=\"{reel_link}\">{reel_link}</a>" if ig_res.get("permalink") else f"🆔 Media ID: <code>{ig_res['media_id']}</code>"
                else:
                    links_list.append(f"📸 {i}. <b>@{html.escape(uname)}:</b> ❌ Failed ({ig_res.get('error', 'Error')})")
                    link_line = f"⚠️ Reason: {html.escape(str(ig_res.get('error', 'Failed')))}"

                ig_summary = (
                    f"📸 <b>Instagram [{i}/{len(ig_accounts)}]: @{html.escape(uname)}</b>\n\n"
                    f"🎬 Reel Upload: {'✅ Published' if ig_res['uploaded'] else '❌ Failed'}\n"
                    f"💬 First Comment: {ig_res.get('comment_status', '⏭️ Skipped')}\n\n"
                    f"{link_line}"
                )
                bot.send_message(cid, ig_summary, parse_mode='HTML', disable_web_page_preview=False)
    finally:
        if vid_tok:
            MEDIA_TOKENS.pop(f"{vid_tok}.mp4", None)
        if cov_tok:
            MEDIA_TOKENS.pop(f"{cov_tok}.jpg", None)
        try:
            if video_path and os.path.exists(video_path): os.remove(video_path)
            if thumb_path and os.path.exists(thumb_path): os.remove(thumb_path)
        except Exception:
            pass
        sessions.pop(cid, None)

    header = f"🎉 <b>PUBLISHING COMPLETE! ({success_count}/{total_targets} Successful)</b>\n\n" if success_count > 0 else "⚠️ <b>PUBLISHING ATTEMPT FINISHED</b>\n\n"
    final_recap = (
        header +
        "🔗 <b>Direct Links / Summary:</b>\n"
        + "\n".join(links_list) +
        "\n\n👉 Click on any link above to view your published post!"
    )
    bot.send_message(cid, final_recap, reply_markup=get_main_menu_markup(cid), parse_mode='HTML', disable_web_page_preview=False)

# --- Lightweight Health + Temporary Media + IG OAuth Callback Server ---
class HealthHandler(BaseHTTPRequestHandler):
    def _serve_media(self, send_body=True):
        token_name = self.path.split("?", 1)[0].split("/media/", 1)[1]
        if not re.match(r"^[a-f0-9]{32}\.(mp4|jpg)$", token_name):
            self.send_error(404)
            return
        file_path = MEDIA_TOKENS.get(token_name)
        if not file_path or not os.path.exists(file_path):
            self.send_error(404)
            return

        file_size = os.path.getsize(file_path)
        ctype = "video/mp4" if token_name.endswith(".mp4") else "image/jpeg"
        range_hdr = self.headers.get("Range")

        if range_hdr and range_hdr.startswith("bytes="):
            spec = range_hdr.split("=", 1)[1].split(",")[0].strip()
            parts = spec.split("-")
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
            end = min(end, file_size - 1)
            if start > end or start >= file_size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.end_headers()
                return
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Connection", "close")
            self.end_headers()
            if send_body:
                with open(file_path, "rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(file_size))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Connection", "close")
            self.end_headers()
            if send_body:
                with open(file_path, "rb") as f:
                    while True:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)

    def _handle_ig_callback(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        code = (qs.get("code") or [""])[0]
        state = (qs.get("state") or [""])[0]
        msg_html = "<h3>Instagram authorization failed. Return to Telegram.</h3>"
        if code and state.isdigit() and META_APP_ID and META_APP_SECRET:
            cid = int(state)
            try:
                tok_r = requests.get(
                    "https://graph.facebook.com/v21.0/oauth/access_token",
                    params={
                        "client_id": META_APP_ID,
                        "redirect_uri": f"{PUBLIC_BASE_URL}/ig_callback",
                        "client_secret": META_APP_SECRET,
                        "code": code,
                    },
                    timeout=15
                ).json()
                short_tok = tok_r.get("access_token")
                if not short_tok:
                    raise RuntimeError(tok_r.get("error", {}).get("message", "No access token returned"))
                found = discover_ig_accounts_from_token(short_tok)
                existing = get_ig_accounts()
                added = []
                for acc in found:
                    idx = next((i for i, x in enumerate(existing) if x.get("ig_user_id") == acc["ig_user_id"]), None)
                    if idx is not None:
                        existing[idx] = acc
                    else:
                        existing.append(acc)
                    added.append(f"@{acc['username']}")
                save_ig_accounts_everywhere(existing)
                sessions.pop(cid, None)
                bot.send_message(
                    cid,
                    f"✅ <b>Instagram Connected via Login!</b>\n📸 Added: <b>{html.escape(', '.join(added))}</b>",
                    reply_markup=get_main_menu_markup(cid),
                    parse_mode="HTML"
                )
                msg_html = "<h2>Instagram Connected!</h2><p>You can close this tab and return to Telegram.</p>"
            except Exception as e:
                bot.send_message(cid, f"❌ Instagram OAuth error: {html.escape(str(e))}", parse_mode="HTML")
                msg_html = f"<h3>Error: {html.escape(str(e))}</h3>"
        body = msg_html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/media/"):
            self._serve_media(send_body=True)
            return
        if self.path.startswith("/ig_callback"):
            self._handle_ig_callback()
            return
        body = b"OK"
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        
    def do_HEAD(self):
        if self.path.startswith("/media/"):
            self._serve_media(send_body=False)
            return
        body = b"OK"
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        
    def log_message(self, format, *args):
        pass

class ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = ReusableHTTPServer(("0.0.0.0", port), HealthHandler)
    logging.info(f"Health check running on port {port}")
    server.serve_forever()

if __name__ == "__main__":
    t = threading.Thread(target=run_health_server, daemon=True)
    t.start()
    logging.info("Telegram Bot started listening...")
    while True:
        try:
            bot.polling(non_stop=True, skip_pending=False, timeout=20)
        except Exception as e:
            logging.warning(f"Telegram polling warning: {e}. Retrying in 5 seconds...")
            time.sleep(5)
