from flask import Flask, render_template, request, jsonify, redirect, url_for, flash, send_from_directory, make_response, session
from werkzeug.utils import secure_filename
import os
import json
import subprocess
import threading
import time
from datetime import datetime, timedelta
import logging
import signal
import sys
import uuid
import csv
import io
import shutil
import requests
from PIL import Image
import hashlib
import tempfile
import pandas as pd
from google.oauth2 import credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
import google.auth.transport.requests
import secrets
from functools import wraps
import re

# Initialize Flask app
app = Flask(__name__)
app.secret_key = 'your-secret-key-change-this-to-something-secure'

# ======== AUTENTIKASI ========
# Simple user database (in a real application, use a proper database)
USERS = {
    "admin": {
        "password": "bismill43h",  # In production, use hashed passwords
        "role": "admin"
    },
    "user": {
        "password": "user123",   # In production, use hashed passwords
        "role": "user"
    }
}

# Login required decorator
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'logged_in' not in session:
            flash('You need to login first', 'danger')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

# Admin required decorator
def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'logged_in' not in session:
            flash('You need to login first', 'danger')
            return redirect(url_for('login'))
        if session.get('role') != 'admin':
            flash('Admin access required', 'danger')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return decorated_function

# Login route
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        remember_me = request.form.get('remember_me') == 'on'
        
        # Check if user exists and password matches
        if username in USERS and USERS[username]['password'] == password:
            session['logged_in'] = True
            session['username'] = username
            session['role'] = USERS[username]['role']
            
            if remember_me:
                session.permanent = True
            
            flash('Login successful!', 'success')
            return redirect(url_for('index'))
        else:
            flash('Invalid username or password', 'danger')
    
    return render_template('login.html')

# Logout route
@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out', 'info')
    return redirect(url_for('login'))
# ==========================

# Configuration
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'uploads')
VIDEO_FOLDER = os.path.join(UPLOAD_FOLDER, 'videos')
THUMBNAIL_FOLDER = os.path.join(UPLOAD_FOLDER, 'thumbnails')
LOGS_FOLDER = os.path.join(BASE_DIR, 'logs')
PLAYLISTS_FOLDER = os.path.join(BASE_DIR, 'playlists')
TEMPLATES_FOLDER = os.path.join(BASE_DIR, 'templates', 'stream_configs')
TOKENS_FOLDER = os.path.join(BASE_DIR, 'tokens')
CSV_FOLDER = os.path.join(BASE_DIR, 'csv_uploads')
ALLOWED_VIDEO_EXTENSIONS = {'mp4', 'avi', 'mov', 'mkv', 'flv', 'webm'}
ALLOWED_IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'png', 'gif', 'webp'}
ALLOWED_CSV_EXTENSIONS = {'csv'}
FFMPEG_PATH = 'ffmpeg'
MAX_FILE_SIZE = 1024 * 1024 * 1024  # 1GB

# DESKTOP-STYLE CONSTANTS - Adaptasi dari script desktop yang stabil
MAX_RETRIES = 3
RETRY_DELAY = 10

# Global variables for multi-stream management
streaming_status = {
    'log_messages': []
}
stream_configs = {}  # Store stream configurations
active_streams = {}  # Store active stream processes
status_threads = {}  # Store status update threads
stop_flags = {}     # Store stop flags for each stream
youtube_tokens = {}  # Store YouTube tokens by stream_id
csv_title_data = {}  # Store CSV title data by upload_id
live_video_ids = {}  # Store live video IDs by stream ID

# App start time for uptime tracking
app.start_time = time.time()

# Setup logging
os.makedirs(LOGS_FOLDER, exist_ok=True)
log_file = os.path.join(LOGS_FOLDER, 'streamer.log')
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(log_file),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

def add_log_message(message):
    """Add message to log"""
    logger.info(message)
    streaming_status['log_messages'].append({
        'timestamp': datetime.now().isoformat(),
        'message': message
    })
    if len(streaming_status['log_messages']) > 100:
        streaming_status['log_messages'] = streaming_status['log_messages'][-100:]

def allowed_file(filename, file_type):
    """Check if file extension is allowed"""
    if not filename or '.' not in filename:
        return False
    
    extension = filename.rsplit('.', 1)[1].lower()
    
    if file_type == 'video':
        return extension in ALLOWED_VIDEO_EXTENSIONS
    elif file_type == 'image':
        return extension in ALLOWED_IMAGE_EXTENSIONS
    elif file_type == 'csv':
        return extension in ALLOWED_CSV_EXTENSIONS
    return False

def get_file_info(filepath):
    """Get file information including size and duration for videos"""
    try:
        if not os.path.exists(filepath):
            return {'file_size': 0, 'uploaded_at': datetime.now().isoformat()}
            
        file_size = os.path.getsize(filepath)
        file_info = {
            'file_size': file_size,
            'uploaded_at': datetime.now().isoformat()
        }
        
        # Try to get video duration using ffprobe
        if filepath.lower().endswith(('.mp4', '.avi', '.mov', '.mkv', '.flv', '.webm')):
            try:
                cmd = ['ffprobe', '-v', 'quiet', '-print_format', 'json', '-show_format', '-show_streams', filepath]
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                if result.returncode == 0:
                    probe_data = json.loads(result.stdout)
                    if 'format' in probe_data and 'duration' in probe_data['format']:
                        file_info['duration'] = float(probe_data['format']['duration'])
                    else:
                        file_info['duration'] = 0
                else:
                    file_info['duration'] = 0
            except (subprocess.TimeoutExpired, json.JSONDecodeError, Exception):
                file_info['duration'] = 0
        
        return file_info
    except Exception as e:
        logger.error(f"Error getting file info: {e}")
        return {'file_size': 0, 'uploaded_at': datetime.now().isoformat(), 'duration': 0}

def validate_youtube_token(token_data):
    """Validate YouTube token data structure and content"""
    try:
        if not isinstance(token_data, dict):
            raise ValueError("Token data must be a JSON object")
        
        # Required fields for YouTube API token
        required_fields = ['token', 'refresh_token', 'client_id', 'client_secret']
        
        for field in required_fields:
            if field not in token_data or not token_data[field]:
                raise ValueError(f"Missing or empty required field: {field}")
        
        # Validate scopes if provided
        if 'scopes' in token_data and token_data['scopes']:
            required_scope = 'https://www.googleapis.com/auth/youtube.force-ssl'
            if required_scope not in token_data['scopes']:
                raise ValueError(f"Token missing required YouTube scope: {required_scope}")
        
        # Validate token format (basic check)
        if not token_data['token'].startswith('ya29.'):
            raise ValueError("Invalid token format - should start with 'ya29.'")
        
        # Validate client_id format
        if not token_data['client_id'].endswith('.apps.googleusercontent.com'):
            raise ValueError("Invalid client_id format")
        
        return {'success': True, 'message': 'Token validation successful'}
        
    except Exception as e:
        return {'success': False, 'error': str(e)}

def refresh_youtube_token(token_data):
    """Refresh an expired YouTube token using refresh token"""
    try:
        if 'refresh_token' not in token_data or not token_data['refresh_token']:
            return {'success': False, 'error': 'No refresh token available'}
        
        # Prepare refresh request
        refresh_data = {
            'client_id': token_data['client_id'],
            'client_secret': token_data['client_secret'],
            'refresh_token': token_data['refresh_token'],
            'grant_type': 'refresh_token'
        }
        
        # Make refresh request
        response = requests.post(
            'https://oauth2.googleapis.com/token',
            data=refresh_data,
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
            timeout=30
        )
        
        if response.status_code == 200:
            refresh_response = response.json()
            
            # Update token data with new values
            token_data['token'] = refresh_response['access_token']
            
            # Calculate new expiry time (usually 1 hour from now)
            expires_in = refresh_response.get('expires_in', 3600)
            expiry_time = datetime.now() + timedelta(seconds=expires_in)
            token_data['expiry'] = expiry_time.isoformat()
            
            # Update scopes if provided
            if 'scope' in refresh_response:
                token_data['scopes'] = refresh_response['scope'].split(' ')
            
            add_log_message("YouTube token refreshed successfully")
            return {'success': True, 'token_data': token_data}
        else:
            error_data = response.json() if response.headers.get('content-type', '').startswith('application/json') else {}
            error_message = error_data.get('error_description', error_data.get('error', 'Unknown error'))
            add_log_message(f"Failed to refresh token: {error_message}")
            return {'success': False, 'error': error_message}
            
    except Exception as e:
        add_log_message(f"Error refreshing token: {str(e)}")
        return {'success': False, 'error': str(e)}

def save_token_to_storage(token_id, token_data):
    """Save updated token data to storage"""
    try:
        os.makedirs(TOKENS_FOLDER, exist_ok=True)
        token_file_path = os.path.join(TOKENS_FOLDER, f"{token_id}.json")
        
        with open(token_file_path, 'w', encoding='utf-8') as f:
            json.dump(token_data, f, indent=2, ensure_ascii=False)
        
        # Update in-memory cache if exists
        if token_id in youtube_tokens:
            youtube_tokens[token_id]['data'] = token_data
        
        logger.info(f"Token {token_id} saved successfully")
        return True
        
    except Exception as e:
        logger.error(f"Error saving token {token_id}: {e}")
        return False

def log_refresh_attempt(token_id, success, message):
    """Log refresh attempt for monitoring"""
    try:
        log_entry = {
            'token_id': token_id,
            'timestamp': datetime.now().isoformat(),
            'success': success,
            'message': message
        }
        
        # Save to log file
        log_file = os.path.join(LOGS_FOLDER, 'token_refresh_log.json')
        
        # Load existing logs
        try:
            with open(log_file, 'r') as f:
                logs = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            logs = []
            
        logs.append(log_entry)
        
        # Keep only last 1000 entries
        logs = logs[-1000:]
        
        with open(log_file, 'w') as f:
            json.dump(logs, f, indent=2)
            
        # Also add to main log
        add_log_message(f"Token refresh attempt: {token_id} - {'Success' if success else 'Failed'}: {message}")
            
    except Exception as e:
        logger.error(f"Error logging refresh attempt: {e}")

def get_youtube_service(token_data):
    """Get YouTube API service using token with automatic refresh"""
    try:
        # Check if token is expired
        expiry_time = token_data.get('expiry')
        if expiry_time:
            try:
                expiry_date = datetime.fromisoformat(expiry_time.replace('Z', '+00:00'))
                if expiry_date <= datetime.now():
                    add_log_message("Token has expired, attempting to refresh...")
                    refresh_result = refresh_youtube_token(token_data)
                    if not refresh_result['success']:
                        return None, None
                    # Update token data with refreshed token
                    token_data = refresh_result['token_data']
            except Exception as e:
                add_log_message(f"Error checking token expiry: {e}")
        
        # Create credentials from token data
        credentials_obj = credentials.Credentials(
            token=token_data['token'],
            refresh_token=token_data['refresh_token'],
            token_uri=token_data.get('token_uri', 'https://oauth2.googleapis.com/token'),
            client_id=token_data['client_id'],
            client_secret=token_data['client_secret'],
            scopes=token_data.get('scopes', ['https://www.googleapis.com/auth/youtube.force-ssl'])
        )
        
        # Create YouTube service
        youtube = build('youtube', 'v3', credentials=credentials_obj)
        return youtube, credentials_obj
    except Exception as e:
        logger.error(f"Error creating YouTube service: {e}")
        return None, None

def get_youtube_video_metadata(youtube, video_id):
    """Get video metadata from YouTube API"""
    try:
        request = youtube.videos().list(
            part="snippet,contentDetails",
            id=video_id
        )
        response = request.execute()
        
        if response['items']:
            video = response['items'][0]
            snippet = video['snippet']
            
            return {
                'success': True,
                'title': snippet.get('title', ''),
                'description': snippet.get('description', ''),
                'thumbnail_url': snippet.get('thumbnails', {}).get('maxres', {}).get('url', 
                                snippet.get('thumbnails', {}).get('high', {}).get('url', '')),
                'duration': video.get('contentDetails', {}).get('duration', ''),
                'tags': snippet.get('tags', [])
            }
    except Exception as e:
        logger.error(f"Error getting video metadata: {e}")
        return {'success': False, 'error': str(e)}

def download_youtube_thumbnail(thumbnail_url, save_path):
    """Download thumbnail from YouTube"""
    try:
        if not thumbnail_url:
            return False
            
        response = requests.get(thumbnail_url, timeout=30)
        if response.status_code == 200:
            with open(save_path, 'wb') as f:
                f.write(response.content)
            return True
        return False
    except Exception as e:
        logger.error(f"Error downloading thumbnail: {e}")
        return False

def auto_fetch_youtube_metadata(youtube, video_ids, stream_config):
    """Auto fetch titles and thumbnails from YouTube for a list of video IDs"""
    try:
        updated_playlist = []
        
        for i, video_id in enumerate(video_ids):
            if not video_id.strip():
                continue
                
            # Get metadata from YouTube
            metadata = get_youtube_video_metadata(youtube, video_id.strip())
            
            if metadata['success']:
                # Create playlist item
                playlist_item = {
                    'title': metadata['title'],
                    'video': f"auto_video_{i+1}.mp4",  # Placeholder, akan diganti saat upload
                    'thumbnail': f"auto_thumb_{i+1}.jpg",
                    'duration': stream_config.get('video_duration', 3),
                    'video_id': video_id.strip(),
                    'custom_description': metadata['description'],
                    'youtube_url': f"https://www.youtube.com/watch?v={video_id.strip()}",
                    'tags': metadata.get('tags', []),
                    'auto_fetched': True
                }
                
                # Download thumbnail if URL exists
                if metadata['thumbnail_url']:
                    thumbnail_filename = f"auto_thumb_{video_id.strip()}.jpg"
                    thumbnail_path = os.path.join(THUMBNAIL_FOLDER, thumbnail_filename)
                    
                    if download_youtube_thumbnail(metadata['thumbnail_url'], thumbnail_path):
                        playlist_item['thumbnail'] = thumbnail_filename
                        add_log_message(f"Downloaded thumbnail for: {metadata['title']}")
                
                updated_playlist.append(playlist_item)
                add_log_message(f"Fetched metadata for: {metadata['title']}")
            else:
                add_log_message(f"Failed to fetch metadata for video ID: {video_id}")
        
        return {
            'success': True,
            'playlist': updated_playlist,
            'count': len(updated_playlist)
        }
        
    except Exception as e:
        logger.error(f"Error in auto fetch: {e}")
        return {'success': False, 'error': str(e)}

def get_video_resolution(video_path):
    """Get video resolution using ffprobe"""
    try:
        cmd = [
            'ffprobe', '-v', 'quiet', '-print_format', 'json', 
            '-show_streams', video_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        
        if result.returncode == 0:
            probe_data = json.loads(result.stdout)
            
            # Find video stream
            for stream in probe_data.get('streams', []):
                if stream.get('codec_type') == 'video':
                    width = stream.get('width', 0)
                    height = stream.get('height', 0)
                    
                    if width > 0 and height > 0:
                        return width, height
        
        return None, None
    except Exception as e:
        logger.error(f"Error getting video resolution: {e}")
        return None, None

def get_youtube_stream_format(width, height):
    """Determine the best YouTube stream format based on video resolution"""
    if width is None or height is None:
        return "720p", "1280x720"  # Default fallback
    
    # YouTube supported resolutions for live streaming
    aspect_ratio = width / height
    
    # Determine the closest YouTube standard resolution
    if width >= 1920 and height >= 1080:
        return "1080p", "1920x1080"
    elif width >= 1280 and height >= 720:
        return "720p", "1280x720"
    elif width >= 854 and height >= 480:
        return "480p", "854x480"
    elif width >= 640 and height >= 360:
        return "360p", "640x360"
    else:
        return "240p", "426x240"

def generate_thumbnail(video_path, thumbnail_path):
    """Generate thumbnail from video using ffmpeg - only one thumbnail"""
    try:
        # Check if thumbnail already exists
        if os.path.exists(thumbnail_path):
            add_log_message(f"Thumbnail already exists: {os.path.basename(thumbnail_path)}")
            return True
            
        cmd = [
            'ffmpeg', '-i', video_path, '-ss', '00:00:01', '-vframes', '1',
            '-vf', 'scale=1280:720', '-y', thumbnail_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        
        if result.returncode == 0:
            add_log_message(f"Generated thumbnail: {os.path.basename(thumbnail_path)}")
            return True
        else:
            logger.error(f"FFmpeg error: {result.stderr}")
            return False
    except Exception as e:
        logger.error(f"Error generating thumbnail: {e}")
        return False

def auto_match_thumbnails():
    """Auto-match videos with thumbnails based on filename similarity"""
    try:
        videos = []
        thumbnails = []
        
        if os.path.exists(VIDEO_FOLDER):
            videos = [f for f in os.listdir(VIDEO_FOLDER) if allowed_file(f, 'video')]
        
        if os.path.exists(THUMBNAIL_FOLDER):
            thumbnails = [f for f in os.listdir(THUMBNAIL_FOLDER) if allowed_file(f, 'image')]
        
        matched_count = 0
        for video in videos:
            video_name = os.path.splitext(video)[0]
            for thumbnail in thumbnails:
                thumbnail_name = os.path.splitext(thumbnail)[0]
                if video_name.lower() == thumbnail_name.lower() or thumbnail_name.lower().startswith(video_name.lower()):
                    matched_count += 1
                    break
        
        return matched_count
    except Exception as e:
        logger.error(f"Error in auto-match: {e}")
        return 0

def load_stream_configs():
    """Load stream configurations from file"""
    global stream_configs
    config_file = os.path.join(BASE_DIR, 'streams.json')
    try:
        if os.path.exists(config_file):
            with open(config_file, 'r', encoding='utf-8') as f:
                stream_configs = json.load(f)
        else:
            stream_configs = {}
    except Exception as e:
        add_log_message(f'Error loading stream configs: {str(e)}')
        stream_configs = {}

def save_stream_configs():
    """Save stream configurations to file"""
    try:
        config_file = os.path.join(BASE_DIR, 'streams.json')
        # Remove process objects before saving (can't serialize)
        serializable_configs = {}
        for stream_id, config in stream_configs.items():
            config_copy = config.copy()
            config_copy.pop('process', None)
            serializable_configs[stream_id] = config_copy
        
        with open(config_file, 'w', encoding='utf-8') as f:
            json.dump(serializable_configs, f, indent=2, ensure_ascii=False)
        add_log_message('Stream configurations saved successfully')
        return True
    except Exception as e:
        add_log_message(f'Error saving stream configs: {str(e)}')
        return False

def update_stream_status(stream_id):
    """Update stream status in background thread"""
    global stop_flags
    
    while not stop_flags.get(stream_id, False):
        try:
            if stream_id in active_streams and stream_id in stream_configs:
                stream = active_streams[stream_id]
                config = stream_configs[stream_id]
                
                if stream['process'] and stream['process'].poll() is None:
                    # Stream is still running
                    elapsed = (datetime.now() - stream['start_time']).total_seconds()
                    config['elapsed'] = int(elapsed)
                    config['active'] = True
                    
                    # Update progress
                    video_duration_hours = config.get('video_duration', 0)
                    if video_duration_hours > 0:
                        video_duration_seconds = video_duration_hours * 3600
                        progress = min((elapsed / video_duration_seconds) * 100, 100)
                        config['progress'] = progress
                    else:
                        # Duration 0 = infinite, show 100% with animation
                        config['progress'] = 100
                else:
                    # Stream has ended
                    config['active'] = False
                    config['elapsed'] = 0
                    config['progress'] = 0
                    if stream_id in active_streams:
                        del active_streams[stream_id]
            
            time.sleep(1)
        except Exception as e:
            logger.error(f"Error updating status for stream {stream_id}: {str(e)}")
            time.sleep(1)

def stop_stream(stream_id):
    """Stop a specific stream"""
    global active_streams, stop_flags, status_threads
    
    try:
        # Set stop flag
        stop_flags[stream_id] = True
        
        # Stop FFmpeg process
        if stream_id in active_streams:
            stream = active_streams[stream_id]
            if stream['process']:
                try:
                    stream['process'].terminate()
                    stream['process'].wait(timeout=5)
                except subprocess.TimeoutExpired:
                    stream['process'].kill()
                    stream['process'].wait()
                except Exception as e:
                    add_log_message(f'Error stopping FFmpeg for stream {stream_id}: {str(e)}')
            
            del active_streams[stream_id]
        
        # Update stream config
        if stream_id in stream_configs:
            stream_configs[stream_id]['active'] = False
            stream_configs[stream_id]['elapsed'] = 0
            stream_configs[stream_id]['progress'] = 0
        
        # Clean up status thread
        if stream_id in status_threads:
            del status_threads[stream_id]
        
        # Clean up live video ID
        if stream_id in live_video_ids:
            del live_video_ids[stream_id]
        
        add_log_message(f'Stream {stream_id} stopped successfully')
        
    except Exception as e:
        add_log_message(f'Error stopping stream {stream_id}: {str(e)}')

# ===== DESKTOP-STYLE STREAMING FUNCTIONS - Adaptasi dari script desktop =====

def create_youtube_live_stream_optimized(youtube, stream_config, current_item, video_path):
    """Create YouTube live stream with automatic resolution detection and improved error handling"""
    try:
        title = current_item.get('title', stream_config.get('name', 'Live Stream'))
        privacy_status = 'public'
        description = ''
        
        add_log_message(f'🎬 Setting up YouTube live stream: {title[:50]}...')
        
        # Step 1: Get video resolution
        add_log_message('📏 Detecting video resolution...')
        width, height = get_video_resolution(video_path)
        
        if width and height:
            add_log_message(f'📐 Video resolution: {width}x{height}')
        else:
            add_log_message('⚠️ Could not detect resolution, using default 720p')
            width, height = 1280, 720
        
        # Step 2: Determine YouTube stream format
        stream_format, resolution = get_youtube_stream_format(width, height)
        add_log_message(f'🎯 Using YouTube format: {stream_format} ({resolution})')
        
        # Step 3: Create broadcast
        add_log_message('📺 Creating broadcast...')
        broadcast_request = youtube.liveBroadcasts().insert(
            part="snippet,status,contentDetails",
            body={
                "snippet": {
                    "title": title,
                    "description": description,
                    "scheduledStartTime": datetime.now().isoformat() + 'Z'
                },
                "status": {
                    "privacyStatus": privacy_status,
                    "selfDeclaredMadeForKids": False
                },
                "contentDetails": {
                    "enableAutoStart": True,
                    "enableAutoStop": True,
                    "enableDvr": True,
                    "enableContentEncryption": False,
                    "enableEmbed": True,
                    "recordFromStart": True
                }
            }
        )
        
        broadcast = broadcast_request.execute()
        broadcast_id = broadcast["id"]
        add_log_message(f'✅ Broadcast created: {broadcast_id}')
        
        # Step 4: Upload thumbnail if available
        thumbnail_uploaded = False
        if current_item.get('thumbnail'):
            thumbnail_path = os.path.join(THUMBNAIL_FOLDER, current_item['thumbnail'])
            if os.path.exists(thumbnail_path):
                try:
                    add_log_message('📸 Uploading thumbnail...')
                    media = MediaFileUpload(thumbnail_path, mimetype='image/jpeg', resumable=True)
                    youtube.thumbnails().set(
                        videoId=broadcast_id,
                        media_body=media
                    ).execute()
                    add_log_message('✅ Thumbnail uploaded')
                    thumbnail_uploaded = True
                    time.sleep(2)
                except HttpError as e:
                    error_details = json.loads(e.content.decode())
                    error_message = error_details.get('error', {}).get('message', str(e))
                    if "uploadRateLimitExceeded" in error_message:
                        add_log_message('⚠️ Thumbnail upload rate limit exceeded, skipping thumbnail')
                    else:
                        add_log_message(f'⚠️ Thumbnail upload failed: {error_message}')
                except Exception as e:
                    add_log_message(f'⚠️ Thumbnail upload error: {str(e)}')
        
        # Step 5: Create stream
        add_log_message('🔄 Creating stream...')
        
        resolution_mapping = {
            "1920x1080": "1080p",
            "1280x720": "720p",
            "854x480": "480p",
            "640x360": "360p",
            "426x240": "240p"
        }
        
        youtube_resolution = resolution_mapping.get(resolution, "720p")
        
        stream_body = {
            "snippet": {
                "title": f"Stream - {stream_format}",
                "description": f"Live stream in {stream_format}"
            },
            "cdn": {
                "format": stream_format,
                "ingestionType": "rtmp",
                "resolution": youtube_resolution,
                "frameRate": "30fps"
            },
            "contentDetails": {
                "isReusable": False
            }
        }
        
        try:
            stream_request = youtube.liveStreams().insert(
                part="snippet,cdn,contentDetails",
                body=stream_body
            )
            
            stream = stream_request.execute()
            
            stream_id = stream.get("id")
            if not stream_id:
                raise ValueError("Stream ID not found in API response")
            
            cdn_info = stream.get("cdn", {})
            if not cdn_info:
                raise ValueError("CDN information not found in API response")
            
            ingestion_info = cdn_info.get("ingestionInfo", {})
            stream_name = ingestion_info.get("streamName")
            
            if not stream_name:
                stream_name = stream_config.get('stream_key', '')
                add_log_message(f'⚠️ Using user-provided stream key as fallback')
            else:
                add_log_message(f'✅ Found streamName: {stream_name}')
            
            stream_url = ingestion_info.get("ingestionAddress", "rtmp://a.rtmp.youtube.com/live2")
            backup_url = ingestion_info.get("backupIngestionAddress", "")
            
            add_log_message(f'✅ Stream created: {stream_id}')
            add_log_message(f'🔑 Stream name: {stream_name}')
            add_log_message(f'🔗 Stream URL: {stream_url}')
            
        except HttpError as e:
            error_details = json.loads(e.content.decode())
            error_message = error_details.get('error', {}).get('message', str(e))
            add_log_message(f'❌ Stream creation failed: {error_message}')
            raise Exception(f"YouTube API error: {error_message}")
        except Exception as e:
            add_log_message(f'❌ Stream creation failed: {str(e)}')
            raise e
        
        # Step 6: Bind broadcast to stream
        add_log_message('🔗 Binding broadcast to stream...')
        try:
            youtube.liveBroadcasts().bind(
                part="id,contentDetails",
                id=broadcast_id,
                streamId=stream_id
            ).execute()
            add_log_message('✅ Broadcast bound to stream')
        except Exception as e:
            add_log_message(f'⚠️ Binding failed: {str(e)}')
        
        # Step 7: Check status and transition
        try:
            add_log_message('🔍 Checking broadcast status...')
            status_request = youtube.liveBroadcasts().list(
                part="status",
                id=broadcast_id
            )
            status_response = status_request.execute()
            
            if status_response.get('items'):
                current_status = status_response['items'][0].get('status', {}).get('lifeCycleStatus', 'unknown')
                add_log_message(f'📊 Current status: {current_status}')
                
                if current_status not in ['testing', 'live']:
                    try:
                        add_log_message('🔄 Transitioning to testing...')
                        youtube.liveBroadcasts().transition(
                            part="status",
                            broadcastStatus="testing",
                            id=broadcast_id
                        ).execute()
                        add_log_message('✅ Broadcast in testing mode')
                        time.sleep(3)
                    except HttpError as e:
                        error_details = json.loads(e.content.decode())
                        if "invalidTransition" in str(error_details):
                            add_log_message('⚠️ Broadcast already in testing/live mode')
                        else:
                            add_log_message(f'⚠️ Testing transition failed: {str(e)}')
                
                time.sleep(5)
                
                # Try to go live
                status_request = youtube.liveBroadcasts().list(
                    part="status",
                    id=broadcast_id
                )
                status_response = status_request.execute()
                
                if status_response.get('items'):
                    current_status = status_response['items'][0].get('status', {}).get('lifeCycleStatus', 'unknown')
                    
                    if current_status != 'live':
                        try:
                            add_log_message('🔴 Transitioning to live...')
                            youtube.liveBroadcasts().transition(
                                part="status",
                                broadcastStatus="live",
                                id=broadcast_id
                            ).execute()
                            add_log_message('✅ Broadcast is now LIVE!')
                        except HttpError as e:
                            error_details = json.loads(e.content.decode())
                            if "invalidTransition" not in str(error_details):
                                add_log_message(f'⚠️ Live transition failed: {str(e)}')
                            else:
                                add_log_message('⚠️ Broadcast already live or transition not needed')
                    else:
                        add_log_message('✅ Broadcast is already LIVE!')
                        
        except Exception as e:
            add_log_message(f'⚠️ Status check/transition error: {str(e)}')
        
        # Success
        add_log_message(f'🎉 Stream ready!')
        add_log_message(f'   📺 Watch: https://youtube.com/watch?v={broadcast_id}')
        add_log_message(f'   🎬 Resolution: {resolution}')
        
        return True, {
            'broadcast_id': broadcast_id,
            'stream_id': stream_id,
            'stream_name': stream_name,
            'stream_url': stream_url,
            'backup_url': backup_url,
            'watch_url': f'https://youtube.com/watch?v={broadcast_id}',
            'resolution': resolution,
            'format': stream_format
        }
        
    except HttpError as e:
        error_details = json.loads(e.content.decode())
        error_message = error_details.get('error', {}).get('message', str(e))
        logger.error(f"YouTube API Error: {error_message}")
        add_log_message(f'❌ YouTube API Error: {error_message}')
        return False, error_message
        
    except Exception as e:
        logger.error(f"Stream creation error: {e}")
        add_log_message(f'❌ Stream creation failed: {str(e)}')
        return False, str(e)

def create_youtube_live_stream_with_advanced_retry(youtube, stream_config, current_item, video_path, max_retries=3):
    """Create YouTube live stream with advanced retry mechanism for rate limits"""
    for attempt in range(max_retries):
        try:
            add_log_message(f'🔄 Creating stream (attempt {attempt + 1}/{max_retries})')
            
            success, result = create_youtube_live_stream_optimized(
                youtube, stream_config, current_item, video_path
            )
            
            if success:
                return success, result
            else:
                # Check if it's a rate limit error
                if "rateLimitExceeded" in str(result) or "quota" in str(result).lower():
                    if attempt < max_retries - 1:
                        # For rate limits, wait longer
                        wait_time = min(60 * (attempt + 1), 300)  # 60s, 120s, 180s, max 5min
                        add_log_message(f'⏳ Rate limit hit, waiting {wait_time}s before retry...')
                        time.sleep(wait_time)
                        continue
                
                if attempt < max_retries - 1:
                    wait_time = (attempt + 1) * 5  # 5s, 10s, 15s
                    add_log_message(f'⏳ Waiting {wait_time}s before retry...')
                    time.sleep(wait_time)
                else:
                    add_log_message(f'❌ Failed after {max_retries} attempts')
                    return False, result
                    
        except Exception as e:
            if attempt < max_retries - 1:
                wait_time = (attempt + 1) * 5
                add_log_message(f'⚠️ Exception: {str(e)} - retrying in {wait_time}s...')
                time.sleep(wait_time)
            else:
                add_log_message(f'❌ Failed after {max_retries} attempts: {str(e)}')
                return False, str(e)
    
    return False, "Max retries exceeded"

def start_ffmpeg_stream_desktop_style(video_path, stream_url, config):
    """
    Start FFmpeg dengan exact command dari desktop version yang stabil
    """
    try:
        encoding_mode = config.get('encoding_mode', 'no_encoding')
        bitrate = config.get('bitrate', 'copy')
        
        # ADAPTASI: Command structure exact dari desktop version
        if encoding_mode == 'no_encoding' or bitrate.lower() == 'copy':
            # COPY mode - exact dari desktop
            cmd = [
                FFMPEG_PATH, '-re', '-stream_loop', '-1', '-i', video_path,
                '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', 
                '-f', 'flv', stream_url
            ]
            add_log_message("🚀 Using COPY mode (desktop style)")
            
        else:
            # BITRATE mode - exact dari desktop
            try:
                bitrate_value = int(str(bitrate).replace('k', '').replace('kbps', ''))
                bufsize = str(bitrate_value * 2)
                
                cmd = [
                    FFMPEG_PATH, '-re', '-stream_loop', '-1', '-i', video_path,
                    '-c:v', 'libx264', '-b:v', f'{bitrate_value}k', 
                    '-minrate', f'{bitrate_value}k', '-maxrate', f'{bitrate_value}k',
                    '-bufsize', f'{bufsize}k', '-preset', 'veryfast', '-g', '60', 
                    '-c:a', 'aac', '-b:a', '128k', '-ar', '44100',
                    '-f', 'flv', stream_url
                ]
                add_log_message(f"🚀 Using BITRATE mode: {bitrate_value}k (desktop style)")
                
            except ValueError:
                # Fallback to copy if bitrate parsing fails
                cmd = [
                    FFMPEG_PATH, '-re', '-stream_loop', '-1', '-i', video_path,
                    '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', 
                    '-f', 'flv', stream_url
                ]
                add_log_message("🚀 Fallback to COPY mode (desktop style)")
        
        # ADAPTASI: Process creation seperti desktop
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True
        )
        
        add_log_message(f"✅ FFmpeg started with desktop-style command (PID: {process.pid})")
        return process
        
    except Exception as e:
        add_log_message(f"❌ Failed to start FFmpeg: {str(e)}")
        return None

def stream_video_desktop_style(stream_id, title, video_path, thumbnail_path, stream_url, duration_hours, config):
    """
    Stream single video dengan retry logic yang diadaptasi dari desktop version
    """
    global active_streams
    
    retry_count = 0
    
    # ADAPTASI: Retry loop exactly like desktop
    while retry_count < MAX_RETRIES and not stop_flags.get(stream_id, False):
        try:
            add_log_message(f"Preparing to stream: {title} (Attempt {retry_count + 1}/{MAX_RETRIES})")
            
            # ADAPTASI: Start FFmpeg dengan command dari desktop
            ffmpeg_process = start_ffmpeg_stream_desktop_style(video_path, stream_url, config)
            
            if not ffmpeg_process:
                raise Exception("Failed to start FFmpeg process")
            
            # Store active stream info
            active_streams[stream_id] = {
                'process': ffmpeg_process,
                'start_time': datetime.now(),
                'config': config,
                'current_item': {'video': os.path.basename(video_path), 'title': title},
                'retry_count': retry_count
            }
            
            # Update config
            stream_configs[stream_id]['active'] = True
            stream_configs[stream_id]['current_video'] = os.path.basename(video_path)
            stream_configs[stream_id]['elapsed'] = 0
            stream_configs[stream_id]['progress'] = 100  # Always 100% for infinite
            
            add_log_message(f"🚀 FFmpeg started: {title} (PID: {ffmpeg_process.pid})")
            
            # ADAPTASI: Monitor stream exactly like desktop version
            if duration_hours == 0:
                # Infinite loop - run until stopped
                add_log_message(f"♾️  Infinite loop active - streaming until stopped")
                
                while not stop_flags.get(stream_id, False):
                    if ffmpeg_process.poll() is not None:
                        # Process ended unexpectedly - retry logic dari desktop
                        stdout, stderr = ffmpeg_process.communicate()
                        error_msg = stderr.decode() if stderr else 'Unknown error'
                        add_log_message(f"FFmpeg ended unexpectedly: {error_msg}")
                        
                        retry_count += 1
                        if retry_count < MAX_RETRIES:
                            add_log_message(f"Retrying in {RETRY_DELAY} seconds...")
                            time.sleep(RETRY_DELAY)
                            break  # Break to retry
                        else:
                            return False
                    
                    time.sleep(2)  # Check every 2 seconds
                else:
                    # Stopped by user
                    if ffmpeg_process:
                        ffmpeg_process.terminate()
                        try:
                            ffmpeg_process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            ffmpeg_process.kill()
                    return True
            else:
                # Duration-based streaming
                duration_seconds = duration_hours * 3600
                end_time = datetime.now() + timedelta(seconds=duration_seconds)
                add_log_message(f"⏱️  Streaming for {duration_hours} hours")
                
                while not stop_flags.get(stream_id, False) and datetime.now() < end_time:
                    if ffmpeg_process.poll() is not None:
                        # Process ended unexpectedly
                        stdout, stderr = ffmpeg_process.communicate()
                        error_msg = stderr.decode() if stderr else 'Unknown error'
                        add_log_message(f"FFmpeg ended unexpectedly: {error_msg}")
                        
                        retry_count += 1
                        if retry_count < MAX_RETRIES:
                            add_log_message(f"Retrying in {RETRY_DELAY} seconds...")
                            time.sleep(RETRY_DELAY)
                            break  # Break to retry
                        else:
                            return False
                    
                    # Update progress
                    elapsed = (datetime.now() - active_streams[stream_id]['start_time']).total_seconds()
                    progress = min(elapsed / duration_seconds, 1.0) if duration_seconds > 0 else 1.0
                    stream_configs[stream_id]['progress'] = int(progress * 100)
                    stream_configs[stream_id]['elapsed'] = int(elapsed)
                    
                    time.sleep(1)
                else:
                    # Duration completed or stopped
                    if ffmpeg_process:
                        ffmpeg_process.terminate()
                        try:
                            ffmpeg_process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            ffmpeg_process.kill()
                    return True
            
        except Exception as e:
            add_log_message(f"Error streaming {title}: {str(e)} (Attempt {retry_count + 1}/{MAX_RETRIES})")
            retry_count += 1
            
            if retry_count < MAX_RETRIES:
                add_log_message(f"Retrying in {RETRY_DELAY} seconds...")
                time.sleep(RETRY_DELAY)
            else:
                return False
    
    return False

def start_stream_thread_stable_desktop_version(stream_id, config):
    """
    PERBAIKAN: Streaming thread dengan loop logic sederhana seperti desktop asli
    """
    global active_streams, live_video_ids
    
    try:
        playlist = config.get('playlist', [])
        if not playlist:
            add_log_message(f'No playlist found for stream {stream_id}')
            return
        
        # YouTube service setup
        youtube = None
        credentials_obj = None
        youtube_token_id = config.get('youtube_token_id')
        
        if youtube_token_id and youtube_token_id in youtube_tokens:
            token_data = youtube_tokens[youtube_token_id]['data']
            youtube, credentials_obj = get_youtube_service(token_data)
            
            if not youtube:
                add_log_message(f'Failed to create YouTube service for stream {stream_id}')
            else:
                add_log_message(f'✅ YouTube service ready for stream {stream_id}')
        
        # PERBAIKAN: Simple variables seperti desktop asli
        current_video_index = 0
        stream_count = 0
        video_duration_hours = config.get('video_duration', 0)
        
        # Convert hours to seconds
        if video_duration_hours > 0:
            total_duration_seconds = video_duration_hours * 3600
            add_log_message(f'🕐 Total streaming duration: {video_duration_hours} hours ({total_duration_seconds} seconds)')
        else:
            total_duration_seconds = 0  # Infinite
            add_log_message(f'♾️ INFINITE streaming mode')
        
        add_log_message(f'🚀 Starting SIMPLE desktop-style loop')
        add_log_message(f'📋 Playlist: {len(playlist)} videos')
        
        # PERBAIKAN: Create YouTube broadcast ONCE di awal
        rtmp_url = None
        broadcast_id = None
        stream_info = None
        
        if youtube:
            add_log_message(f'🚀 Creating single YouTube broadcast for entire session')
            
            # Use first video for broadcast creation
            first_video = playlist[0]
            first_video_path = os.path.join(VIDEO_FOLDER, first_video['video'])
            
            success, stream_info = create_youtube_live_stream_with_advanced_retry(
                youtube, config, first_video, first_video_path
            )
            
            if success:
                rtmp_url = f"{stream_info['stream_url']}/{stream_info['stream_name']}"
                broadcast_id = stream_info['broadcast_id']
                live_video_ids[stream_id] = broadcast_id
                
                add_log_message(f'✅ Single broadcast created: {broadcast_id}')
                add_log_message(f'🔗 YouTube URL: {stream_info["watch_url"]}')
                add_log_message(f'🎬 Will stream all videos to this single broadcast')
                time.sleep(5)
            else:
                add_log_message(f'❌ Failed to create broadcast, using manual RTMP')
                rtmp_url = f"rtmp://a.rtmp.youtube.com/live2/{config['stream_key']}"
        else:
            rtmp_url = f"rtmp://a.rtmp.youtube.com/live2/{config['stream_key']}"
        
        # PERBAIKAN: Track start time untuk total duration
        session_start_time = time.time()
        
        # PERBAIKAN: Main loop - SIMPLE seperti desktop
        while not stop_flags.get(stream_id, False):
            
            # Check total duration limit
            if total_duration_seconds > 0:
                elapsed_total = time.time() - session_start_time
                if elapsed_total >= total_duration_seconds:
                    add_log_message(f'⏰ Total duration reached: {video_duration_hours} hours')
                    break
            
            # Get current video (with modulo untuk infinite loop)
            current_item = playlist[current_video_index % len(playlist)]
            video_file = current_item['video']
            video_title = current_item.get('title', video_file)
            
            video_path = os.path.join(VIDEO_FOLDER, video_file)
            
            if not os.path.exists(video_path):
                add_log_message(f"❌ Video not found: {video_file} - Skipping")
                current_video_index += 1
                continue
            
            stream_count += 1
            cycle_number = (current_video_index // len(playlist)) + 1
            video_in_cycle = (current_video_index % len(playlist)) + 1
            
            add_log_message(f'🎬 Cycle {cycle_number} | Video {video_in_cycle}/{len(playlist)} | Stream #{stream_count}: {video_title}')
            
            # PERBAIKAN: Stream single video dengan simple logic
            success = stream_single_video_simple(
                stream_id, video_title, video_path, rtmp_url, config, session_start_time, total_duration_seconds
            )
            
            if not success and not stop_flags.get(stream_id, False):
                add_log_message(f'❌ Failed to stream {video_title}, trying next video...')
            
            current_video_index += 1
            
            # PERBAIKAN: Simple pause antara video
            if not stop_flags.get(stream_id, False):
                add_log_message("⏳ Pausing 10 seconds before next video...")
                for i in range(10):
                    if stop_flags.get(stream_id, False):
                        break
                    time.sleep(1)
        
        add_log_message(f'🏁 Desktop-style streaming completed. Total videos streamed: {stream_count}')
        
    except Exception as e:
        add_log_message(f'❌ Desktop-style streaming error for {stream_id}: {str(e)}')
        logger.error(f"Desktop-style streaming error: {str(e)}", exc_info=True)
    finally:
        # Cleanup
        if stream_id in active_streams:
            del active_streams[stream_id]
        if stream_id in stream_configs:
            stream_configs[stream_id]['active'] = False
            stream_configs[stream_id]['elapsed'] = 0
            stream_configs[stream_id]['progress'] = 0
        if stream_id in live_video_ids:
            del live_video_ids[stream_id]
        add_log_message(f'🧹 Cleanup completed for stream {stream_id}')

def stream_single_video_simple(stream_id, title, video_path, rtmp_url, config, session_start_time, total_duration_seconds):
    """
    PERBAIKAN: Stream single video dengan logic simple seperti desktop
    """
    global active_streams
    
    retry_count = 0
    max_retries = 3
    
    while retry_count < max_retries and not stop_flags.get(stream_id, False):
        try:
            add_log_message(f"🚀 Starting: {title} (Attempt {retry_count + 1}/{max_retries})")
            
            # PERBAIKAN: Simple FFmpeg command seperti desktop
            encoding_mode = config.get('encoding_mode', 'no_encoding')
            bitrate = config.get('bitrate', 'copy')
            
            if encoding_mode == 'no_encoding' or bitrate.lower() == 'copy':
                # COPY mode - exact seperti desktop
                cmd = [
                    FFMPEG_PATH, '-re', '-i', video_path,  # PERBAIKAN: Remove -stream_loop untuk single video
                    '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', 
                    '-f', 'flv', rtmp_url
                ]
                add_log_message("🚀 COPY mode (desktop style)")
            else:
                # Bitrate mode
                try:
                    bitrate_value = int(str(bitrate).replace('k', '').replace('kbps', ''))
                    bufsize = str(bitrate_value * 2)
                    
                    cmd = [
                        FFMPEG_PATH, '-re', '-i', video_path,  # PERBAIKAN: Remove -stream_loop
                        '-c:v', 'libx264', '-b:v', f'{bitrate_value}k', 
                        '-minrate', f'{bitrate_value}k', '-maxrate', f'{bitrate_value}k',
                        '-bufsize', f'{bufsize}k', '-preset', 'veryfast', '-g', '60', 
                        '-c:a', 'aac', '-b:a', '128k', '-ar', '44100',
                        '-f', 'flv', rtmp_url
                    ]
                    add_log_message(f"🚀 BITRATE mode: {bitrate_value}k")
                except ValueError:
                    # Fallback
                    cmd = [
                        FFMPEG_PATH, '-re', '-i', video_path,
                        '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', 
                        '-f', 'flv', rtmp_url
                    ]
                    add_log_message("🚀 Fallback COPY mode")
            
            # Start FFmpeg
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True
            )
            
            # Store process info
            active_streams[stream_id] = {
                'process': process,
                'start_time': datetime.now(),
                'config': config,
                'current_item': {'video': os.path.basename(video_path), 'title': title}
            }
            
            # Update config
            stream_configs[stream_id]['active'] = True
            stream_configs[stream_id]['current_video'] = os.path.basename(video_path)
            
            add_log_message(f"✅ FFmpeg started: PID {process.pid}")
            
            # PERBAIKAN: Simple monitoring - wait for process to complete naturally
            video_start_time = time.time()
            last_check_time = time.time()
            
            while not stop_flags.get(stream_id, False):
                # Check if process finished
                if process.poll() is not None:
                    # Process ended
                    return_code = process.returncode
                    
                    if return_code == 0:
                        add_log_message(f"✅ Video completed successfully: {title}")
                        return True
                    else:
                        # Get error output
                        try:
                            stdout, stderr = process.communicate(timeout=5)
                            error_msg = stderr[-500:] if stderr else "Unknown error"
                            add_log_message(f"❌ FFmpeg error (code {return_code}): {error_msg}")
                        except:
                            add_log_message(f"❌ FFmpeg ended with code {return_code}")
                        
                        retry_count += 1
                        if retry_count < max_retries:
                            add_log_message(f"⏳ Retrying in {RETRY_DELAY} seconds...")
                            time.sleep(RETRY_DELAY)
                            break  # Break to retry
                        else:
                            return False
                
                # Check total session duration limit
                if total_duration_seconds > 0:
                    elapsed_total = time.time() - session_start_time
                    if elapsed_total >= total_duration_seconds:
                        add_log_message(f"⏰ Total session duration reached, stopping video")
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                        return True
                
                # Update progress every 10 seconds
                current_time = time.time()
                if current_time - last_check_time >= 10:
                    video_elapsed = current_time - video_start_time
                    add_log_message(f"📊 Video playing: {int(video_elapsed)}s - {title}")
                    
                    # Update progress in config
                    if total_duration_seconds > 0:
                        total_elapsed = current_time - session_start_time
                        progress = min((total_elapsed / total_duration_seconds) * 100, 100)
                        stream_configs[stream_id]['progress'] = int(progress)
                        stream_configs[stream_id]['elapsed'] = int(total_elapsed)
                    else:
                        stream_configs[stream_id]['progress'] = 100  # Infinite mode
                        stream_configs[stream_id]['elapsed'] = int(video_elapsed)
                    
                    last_check_time = current_time
                
                time.sleep(1)  # Check every second
            
            # If we reach here, stop_flag was set
            add_log_message(f"⏹️ Video stopped by user: {title}")
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            return False
            
        except Exception as e:
            add_log_message(f"❌ Error streaming {title}: {str(e)} (Attempt {retry_count + 1}/{max_retries})")
            retry_count += 1
            
            if retry_count < max_retries:
                add_log_message(f"⏳ Retrying in {RETRY_DELAY} seconds...")
                time.sleep(RETRY_DELAY)
            else:
                return False
    
    return False
def test_ffmpeg_installation():
    """Test FFmpeg installation"""
    try:
        result = subprocess.run([FFMPEG_PATH, '-version'], 
                              capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            return {'success': True, 'version': result.stdout.split('\n')[0]}
        else:
            return {'success': False, 'error': result.stderr}
    except Exception as e:
        return {'success': False, 'error': str(e)}

def get_folder_size(folder_path):
    """Calculate folder size in bytes"""
    total_size = 0
    try:
        if os.path.exists(folder_path):
            for dirpath, dirnames, filenames in os.walk(folder_path):
                for filename in filenames:
                    filepath = os.path.join(dirpath, filename)
                    if os.path.exists(filepath):
                        total_size += os.path.getsize(filepath)
    except Exception as e:
        logger.error(f"Error calculating folder size: {e}")
    return total_size

# Google Drive API Functions
def extract_gdrive_id(url):
    """Extract file ID from Google Drive URL"""
    patterns = [
        r'/file/d/([a-zA-Z0-9_-]+)',
        r'/folders/([a-zA-Z0-9_-]+)',
        r'[?&]id=([a-zA-Z0-9_-]+)',
        r'^([a-zA-Z0-9_-]{25,})$',
        r'/open\?id=([a-zA-Z0-9_-]+)',
        r'/d/([a-zA-Z0-9_-]+)/view',
        r'/d/([a-zA-Z0-9_-]+)/edit',
        r'/uc\?export=download&id=([a-zA-Z0-9_-]+)'
    ]
    
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    
    return None

def get_gdrive_service():
    """Get Google Drive service using API key"""
    try:
        api_key_file = os.path.join(BASE_DIR, 'gdrive_api_key.json')
        
        if not os.path.exists(api_key_file):
            return None, "API key not found"
        
        with open(api_key_file, 'r') as f:
            api_key_data = json.load(f)
        
        api_key = api_key_data.get('api_key')
        
        if not api_key:
            return None, "API key is empty"
        
        # Build Drive service with API key (not OAuth2)
        drive_service = build('drive', 'v3', developerKey=api_key)
        return drive_service, None
        
    except Exception as e:
        logger.error(f"Error creating Drive service: {e}")
        return None, str(e)

# ========== ROUTES ==========
@app.route('/')
@login_required
def index():
    """Main dashboard"""
    # Get video count
    video_count = 0
    if os.path.exists(VIDEO_FOLDER):
        video_count = len([f for f in os.listdir(VIDEO_FOLDER) 
                          if os.path.isfile(os.path.join(VIDEO_FOLDER, f)) and allowed_file(f, 'video')])
    
    # Count active streams
    active_count = len([s for s in stream_configs.values() if s.get('active', False)])
    
    return render_template('dashboard.html', 
                         status=streaming_status,
                         stream_configs=stream_configs,
                         total_videos=video_count,
                         active_streams=active_count)

@app.route('/tokens')
@login_required
def token_manager():
    """Token management page"""
    return render_template('token_manager.html')

@app.route('/upload', methods=['GET', 'POST'])
@login_required
def upload():
    """File upload page"""
    # List files for GET request
    videos = []
    thumbnails = []
    
    try:
        if os.path.exists(VIDEO_FOLDER):
            for filename in os.listdir(VIDEO_FOLDER):
                if allowed_file(filename, 'video'):
                    filepath = os.path.join(VIDEO_FOLDER, filename)
                    file_info = get_file_info(filepath)
                    videos.append({
                        'id': hashlib.md5(filename.encode()).hexdigest(),
                        'filename': filename,
                        'title': os.path.splitext(filename)[0],
                        'file_url': f'/uploads/videos/{filename}',
                        'file_size': file_info['file_size'],
                        'duration': file_info.get('duration', 0),
                        'uploaded_at': file_info['uploaded_at'],
                        'thumbnail_url': None  # Will be set if thumbnail exists
                    })
        
        if os.path.exists(THUMBNAIL_FOLDER):
            for filename in os.listdir(THUMBNAIL_FOLDER):
                if allowed_file(filename, 'image'):
                    filepath = os.path.join(THUMBNAIL_FOLDER, filename)
                    file_info = get_file_info(filepath)
                    thumbnails.append({
                        'id': hashlib.md5(filename.encode()).hexdigest(),
                        'filename': filename,
                        'title': os.path.splitext(filename)[0],
                        'file_url': f'/uploads/thumbnails/{filename}',
                        'file_size': file_info['file_size'],
                        'uploaded_at': file_info['uploaded_at']
                    })
        
        # Match thumbnails with videos
        for video in videos:
            video_name = os.path.splitext(video['filename'])[0].lower()
            for thumbnail in thumbnails:
                thumb_name = os.path.splitext(thumbnail['filename'])[0].lower()
                if thumb_name == video_name or thumb_name.startswith(video_name):
                    video['thumbnail_url'] = thumbnail['file_url']
                    break
    
    except Exception as e:
        logger.error(f"Error loading files: {e}")
        videos = []
        thumbnails = []
    
    return render_template('upload.html', videos=videos, thumbnails=thumbnails)

@app.route('/api/upload', methods=['POST'])
@login_required
def api_upload():
    """Handle file upload via API"""
    try:
        if 'file' not in request.files:
            return jsonify({'success': False, 'error': 'No file provided'})
        
        file = request.files['file']
        if file.filename == '':
            return jsonify({'success': False, 'error': 'No file selected'})
        
        # Check file size
        file.seek(0, os.SEEK_END)
        file_size = file.tell()
        file.seek(0)
        
        if file_size > MAX_FILE_SIZE:
            return jsonify({'success': False, 'error': 'File too large (max 1GB)'})
        
        # Determine file type
        is_video = allowed_file(file.filename, 'video')
        is_image = allowed_file(file.filename, 'image')
        
        if not (is_video or is_image):
            return jsonify({'success': False, 'error': 'Invalid file type'})
        
        # Secure filename
        filename = secure_filename(file.filename)
        if not filename:
            return jsonify({'success': False, 'error': 'Invalid filename'})
        
        # Determine save location
        if is_video:
            save_path = os.path.join(VIDEO_FOLDER, filename)
            file_type = 'video'
        else:
            save_path = os.path.join(THUMBNAIL_FOLDER, filename)
            file_type = 'image'
        
        # Check if file already exists
        if os.path.exists(save_path):
            base, ext = os.path.splitext(filename)
            counter = 1
            while os.path.exists(save_path):
                new_filename = f"{base}_{counter}{ext}"
                if is_video:
                    save_path = os.path.join(VIDEO_FOLDER, new_filename)
                else:
                    save_path = os.path.join(THUMBNAIL_FOLDER, new_filename)
                counter += 1
            filename = new_filename
        
        # Save file
        file.save(save_path)
        add_log_message(f'{file_type.title()} uploaded: {filename}')
        
        # Get file info
        file_info = get_file_info(save_path)
        
        # Auto-generate thumbnail for videos if enabled
        auto_thumbnail = request.form.get('auto_thumbnail') == 'true'
        thumbnail_generated = False
        
        if is_video and auto_thumbnail:
            base_name = os.path.splitext(filename)[0]
            thumbnail_filename = f"{base_name}.jpg"
            thumbnail_path = os.path.join(THUMBNAIL_FOLDER, thumbnail_filename)
            
            # Only generate if thumbnail doesn't exist
            if not os.path.exists(thumbnail_path):
                if generate_thumbnail(save_path, thumbnail_path):
                    thumbnail_generated = True
                    add_log_message(f'Auto-generated thumbnail: {thumbnail_filename}')
        
        # Auto-match thumbnails if enabled
        auto_match = request.form.get('auto_match') == 'true'
        if auto_match:
            matched_count = auto_match_thumbnails()
            if matched_count > 0:
                add_log_message(f'Auto-matched {matched_count} thumbnails')
        
        response_data = {
            'success': True,
            'filename': filename,
            'file_type': file_type,
            'file_size': file_info['file_size'],
            'message': f'{file_type.title()} uploaded successfully'
        }
        
        if thumbnail_generated:
            response_data['thumbnail_generated'] = True
            response_data['thumbnail_filename'] = thumbnail_filename
        
        return jsonify(response_data)
        
    except Exception as e:
        logger.error(f"Upload error: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/videos')
@login_required
def get_videos():
    """Get list of uploaded videos with enhanced metadata"""
    try:
        videos = []
        if not os.path.exists(VIDEO_FOLDER):
            return jsonify({'success': True, 'videos': videos})
        
        for filename in os.listdir(VIDEO_FOLDER):
            if allowed_file(filename, 'video'):
                filepath = os.path.join(VIDEO_FOLDER, filename)
                file_info = get_file_info(filepath)
                
                # Check for matching thumbnail
                thumbnail_url = None
                video_name = os.path.splitext(filename)[0].lower()
                
                if os.path.exists(THUMBNAIL_FOLDER):
                    for thumb_file in os.listdir(THUMBNAIL_FOLDER):
                        if allowed_file(thumb_file, 'image'):
                            thumb_name = os.path.splitext(thumb_file)[0].lower()
                            if thumb_name == video_name or thumb_name.startswith(video_name):
                                thumbnail_url = f'/uploads/thumbnails/{thumb_file}'
                                break
                
                video_data = {
                    'id': hashlib.md5(filename.encode()).hexdigest(),
                    'filename': filename,
                    'title': os.path.splitext(filename)[0].replace('_', ' ').replace('-', ' ').title(),
                    'file_url': f'/uploads/videos/{filename}',
                    'thumbnail_url': thumbnail_url,
                    'file_size': file_info['file_size'],
                    'duration': file_info.get('duration', 0),
                    'uploaded_at': file_info['uploaded_at'],
                    'tags': '',
                    'description': ''
                }
                
                videos.append(video_data)
        
        # Sort by upload date (newest first)
        videos.sort(key=lambda x: x['uploaded_at'], reverse=True)
        
        return jsonify({'success': True, 'videos': videos})
        
    except Exception as e:
        logger.error(f"Error getting videos: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/thumbnails')
@login_required
def get_thumbnails():
    """Get list of uploaded thumbnails with enhanced metadata"""
    try:
        thumbnails = []
        if not os.path.exists(THUMBNAIL_FOLDER):
            return jsonify({'success': True, 'thumbnails': thumbnails})
        
        for filename in os.listdir(THUMBNAIL_FOLDER):
            if allowed_file(filename, 'image'):
                filepath = os.path.join(THUMBNAIL_FOLDER, filename)
                file_info = get_file_info(filepath)
                
                thumbnail_data = {
                    'id': hashlib.md5(filename.encode()).hexdigest(),
                    'filename': filename,
                    'title': os.path.splitext(filename)[0].replace('_', ' ').replace('-', ' ').title(),
                    'file_url': f'/uploads/thumbnails/{filename}',
                    'file_size': file_info['file_size'],
                    'uploaded_at': file_info['uploaded_at']
                }
                
                thumbnails.append(thumbnail_data)
        
        # Sort by upload date (newest first)
        thumbnails.sort(key=lambda x: x['uploaded_at'], reverse=True)
        
        return jsonify({'success': True, 'thumbnails': thumbnails})
        
    except Exception as e:
        logger.error(f"Error getting thumbnails: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/tokens', methods=['GET'])
@login_required
def get_all_tokens():
    """Get all available tokens"""
    try:
        tokens_list = []
        if os.path.exists(TOKENS_FOLDER):
            for filename in os.listdir(TOKENS_FOLDER):
                if filename.endswith('.json'):
                    token_path = os.path.join(TOKENS_FOLDER, filename)
                    try:
                        with open(token_path, 'r', encoding='utf-8') as f:
                            token_data = json.load(f)
                        
                        # Extract account info if available
                        account = token_data.get('account', 'Unknown')
                        client_id = token_data.get('client_id', '')
                        client_id_display = client_id[:20] + '...' if len(client_id) > 20 else client_id
                        
                        # Check expiry
                        expiry = token_data.get('expiry', 'Unknown')
                        is_expired = False
                        if expiry != 'Unknown':
                            try:
                                expiry_date = datetime.fromisoformat(expiry.replace('Z', '+00:00'))
                                is_expired = expiry_date <= datetime.now()
                            except:
                                pass
                        
                        tokens_list.append({
                            'id': filename.replace('.json', ''),
                            'filename': filename,
                            'account': account,
                            'client_id': client_id_display,
                            'expiry': expiry,
                            'is_expired': is_expired,
                            'uploaded_at': datetime.fromtimestamp(os.path.getmtime(token_path)).isoformat()
                        })
                    except Exception as e:
                        logger.error(f"Error reading token file {filename}: {e}")
        
        return jsonify({'success': True, 'tokens': tokens_list})
    except Exception as e:
        logger.error(f"Error getting tokens: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/tokens/<token_id>', methods=['GET'])
@login_required
def get_token_details(token_id):
    """Get details of a specific token"""
    try:
        token_path = os.path.join(TOKENS_FOLDER, f"{token_id}.json")
        if not os.path.exists(token_path):
            return jsonify({'success': False, 'error': 'Token not found'})
        
        with open(token_path, 'r', encoding='utf-8') as f:
            token_data = json.load(f)
        
        return jsonify({
            'success': True,
            'token_data': token_data,
            'filename': f"{token_id}.json",
            'uploaded_at': datetime.fromtimestamp(os.path.getmtime(token_path)).isoformat()
        })
    except Exception as e:
        logger.error(f"Error getting token details: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/tokens/<token_id>/refresh', methods=['POST'])
@login_required
def refresh_token_endpoint(token_id):
    """Refresh YouTube OAuth token using refresh_token"""
    try:
        logger.info(f"Starting token refresh for ID: {token_id}")
        
        # Validasi request
        if not token_id:
            return jsonify({
                'success': False,
                'error': 'Token ID is required',
                'error_code': 'MISSING_TOKEN_ID'
            }), 400
        
        # Get token data from storage
        token_path = os.path.join(TOKENS_FOLDER, f"{token_id}.json")
        if not os.path.exists(token_path):
            logger.error(f"Token not found: {token_id}")
            return jsonify({
                'success': False,
                'error': f'Token with ID {token_id} not found',
                'error_code': 'TOKEN_NOT_FOUND'
            }), 404
        
        # Load token data
        try:
            with open(token_path, 'r', encoding='utf-8') as f:
                token_data = json.load(f)
        except Exception as e:
            logger.error(f"Error reading token file: {e}")
            return jsonify({
                'success': False,
                'error': 'Error reading token file',
                'error_code': 'FILE_READ_ERROR'
            }), 500
        
        # Validasi refresh_token
        if not token_data.get('refresh_token'):
            logger.error(f"No refresh_token available for token: {token_id}")
            return jsonify({
                'success': False,
                'error': 'No refresh token available',
                'error_code': 'NO_REFRESH_TOKEN'
            }), 400
        
        # Prepare refresh request
        refresh_url = 'https://oauth2.googleapis.com/token'
        refresh_payload = {
            'client_id': token_data.get('client_id'),
            'client_secret': token_data.get('client_secret'),
            'refresh_token': token_data.get('refresh_token'),
            'grant_type': 'refresh_token'
        }
        
        # Validasi required fields
        missing_fields = [field for field in ['client_id', 'client_secret', 'refresh_token'] 
                         if not refresh_payload.get(field)]
        
        if missing_fields:
            logger.error(f"Missing required fields for refresh: {missing_fields}")
            return jsonify({
                'success': False,
                'error': f'Missing required fields: {", ".join(missing_fields)}',
                'error_code': 'MISSING_FIELDS'
            }), 400
        
        logger.info(f"Making refresh request to Google OAuth2...")
        
        # Make refresh request to Google
        try:
            response = requests.post(
                refresh_url,
                data=refresh_payload,
                headers={'Content-Type': 'application/x-www-form-urlencoded'},
                timeout=30
            )
            
            logger.info(f"Google OAuth response status: {response.status_code}")
            
        except requests.exceptions.Timeout:
            logger.error("Timeout while refreshing token")
            log_refresh_attempt(token_id, False, "Request timeout")
            return jsonify({
                'success': False,
                'error': 'Request timeout while refreshing token',
                'error_code': 'TIMEOUT'
            }), 408
            
        except requests.exceptions.ConnectionError:
            logger.error("Connection error while refreshing token")
            log_refresh_attempt(token_id, False, "Network connection error")
            return jsonify({
                'success': False,
                'error': 'Network connection error',
                'error_code': 'NETWORK_ERROR'
            }), 503
        
        # Handle Google OAuth response
        if response.status_code == 200:
            try:
                refresh_response = response.json()
                logger.info("Token refresh successful")
                
                # Calculate new expiry time
                expires_in = refresh_response.get('expires_in', 3600)  # Default 1 hour
                new_expiry = datetime.now() + timedelta(seconds=expires_in)
                
                # Update token data
                updated_token_data = token_data.copy()
                updated_token_data.update({
                    'token': refresh_response['access_token'],
                    'expiry': new_expiry.isoformat(),
                    'token_type': refresh_response.get('token_type', 'Bearer'),
                    'last_refreshed': datetime.now().isoformat()
                })
                
                # Update refresh_token if new one provided
                if 'refresh_token' in refresh_response:
                    updated_token_data['refresh_token'] = refresh_response['refresh_token']
                    logger.info("New refresh token received")
                
                # Update scope if provided
                if 'scope' in refresh_response:
                    updated_token_data['scopes'] = refresh_response['scope'].split(' ')
                
                # Save updated token to storage
                save_result = save_token_to_storage(token_id, updated_token_data)
                
                if not save_result:
                    logger.error("Failed to save refreshed token")
                    log_refresh_attempt(token_id, False, "Failed to save refreshed token")
                    return jsonify({
                        'success': False,
                        'error': 'Failed to save refreshed token',
                        'error_code': 'SAVE_ERROR'
                    }), 500
                
                # Log successful refresh attempt
                log_refresh_attempt(token_id, True, "Token refreshed successfully")
                
                return jsonify({
                    'success': True,
                    'message': 'Token refreshed successfully',
                    'token_data': updated_token_data,
                    'uploaded_at': token_data.get('uploaded_at', datetime.now().isoformat()),
                    'expires_in': expires_in,
                    'new_expiry': new_expiry.isoformat()
                })
                
            except json.JSONDecodeError:
                logger.error("Invalid JSON response from Google")
                log_refresh_attempt(token_id, False, "Invalid JSON response from Google")
                return jsonify({
                    'success': False,
                    'error': 'Invalid response from Google OAuth server',
                    'error_code': 'INVALID_RESPONSE'
                }), 502
                
        else:
            # Handle OAuth errors
            try:
                error_response = response.json()
                error_description = error_response.get('error_description', 'Unknown error')
                error_type = error_response.get('error', 'oauth_error')
                
                logger.error(f"Google OAuth error: {error_type} - {error_description}")
                
                # Log failed attempt
                log_refresh_attempt(token_id, False, f"{error_type}: {error_description}")
                
                # Map specific OAuth errors
                if error_type == 'invalid_grant':
                    return jsonify({
                        'success': False,
                        'error': 'Refresh token has expired or been revoked. Please re-authenticate.',
                        'error_code': 'REFRESH_TOKEN_EXPIRED',
                        'oauth_error': error_type
                    }), 400
                    
                elif error_type == 'invalid_client':
                    return jsonify({
                        'success': False,
                        'error': 'Invalid client credentials',
                        'error_code': 'INVALID_CLIENT',
                        'oauth_error': error_type
                    }), 400
                
                else:
                    return jsonify({
                        'success': False,
                        'error': f'OAuth error: {error_description}',
                        'error_code': 'OAUTH_ERROR',
                        'oauth_error': error_type
                    }), 400
                    
            except json.JSONDecodeError:
                logger.error(f"Non-JSON error response from Google: {response.text}")
                log_refresh_attempt(token_id, False, f"HTTP {response.status_code} error")
                return jsonify({
                    'success': False,
                    'error': f'Google OAuth server error (HTTP {response.status_code})',
                    'error_code': 'OAUTH_SERVER_ERROR'
                }), response.status_code
    
    except Exception as e:
        logger.error(f"Unexpected error during token refresh: {str(e)}", exc_info=True)
        
        # Log failed attempt
        try:
            log_refresh_attempt(token_id, False, f"Internal error: {str(e)}")
        except:
            pass
        
        return jsonify({
            'success': False,
            'error': 'Internal server error during token refresh',
            'error_code': 'INTERNAL_ERROR'
        }), 500

@app.route('/api/tokens/<token_id>/refresh-history', methods=['GET'])
@login_required
def get_refresh_history(token_id):
    """Get refresh history for a token"""
    try:
        log_file = os.path.join(LOGS_FOLDER, 'token_refresh_log.json')
        
        if not os.path.exists(log_file):
            return jsonify({
                'success': True,
                'history': []
            })
        
        with open(log_file, 'r') as f:
            logs = json.load(f)
        
        # Filter logs for this token
        token_logs = [log for log in logs if log.get('token_id') == token_id]
        
        return jsonify({
            'success': True,
            'history': token_logs[-10:]  # Last 10 attempts
        })
        
    except Exception as e:
        logger.error(f"Error getting refresh history: {e}")
        return jsonify({
            'success': False,
            'error': 'Failed to retrieve refresh history'
        }), 500

@app.route('/api/tokens/<token_id>', methods=['DELETE'])
@login_required
def delete_token(token_id):
    """Delete a token"""
    try:
        token_path = os.path.join(TOKENS_FOLDER, f"{token_id}.json")
        if not os.path.exists(token_path):
            return jsonify({'success': False, 'error': 'Token not found'})
        
        os.remove(token_path)
        
        # Remove from memory if exists
        if token_id in youtube_tokens:
            del youtube_tokens[token_id]
        
        add_log_message(f'Token deleted: {token_id}')
        
        return jsonify({'success': True, 'message': 'Token deleted successfully'})
    except Exception as e:
        logger.error(f"Error deleting token: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/youtube/token', methods=['POST'])
@login_required
def upload_youtube_token():
    """Upload and validate YouTube token JSON"""
    try:
        # Check if file or JSON data is provided
        token_data = None
        
        if 'token_file' in request.files:
            # File upload
            file = request.files['token_file']
            if file.filename == '':
                return jsonify({'success': False, 'error': 'No file selected'})
            
            if not (file.filename.lower().endswith('.json')):
                return jsonify({'success': False, 'error': 'Invalid file type. Only JSON files allowed'})
            
            try:
                file_content = file.read().decode('utf-8')
                token_data = json.loads(file_content)
            except json.JSONDecodeError as e:
                return jsonify({'success': False, 'error': f'Invalid JSON format: {str(e)}'})
                
        elif request.is_json:
            # JSON payload
            request_data = request.get_json()
            if 'token_data' in request_data:
                if isinstance(request_data['token_data'], str):
                    try:
                        token_data = json.loads(request_data['token_data'])
                    except json.JSONDecodeError as e:
                        return jsonify({'success': False, 'error': f'Invalid JSON in token_data: {str(e)}'})
                else:
                    token_data = request_data['token_data']
            else:
                token_data = request_data
        elif 'token_data' in request.form:
            # Form data
            try:
                token_data = json.loads(request.form['token_data'])
            except json.JSONDecodeError as e:
                return jsonify({'success': False, 'error': f'Invalid JSON format: {str(e)}'})
        else:
            return jsonify({'success': False, 'error': 'No token data provided'})
        
        if not token_data:
            return jsonify({'success': False, 'error': 'Empty token data'})
        
        # Validate token structure
        validation_result = validate_youtube_token(token_data)
        if not validation_result['success']:
            return jsonify(validation_result)
        
        # Try to refresh token if it's expired
        expiry_time = token_data.get('expiry')
        if expiry_time:
            try:
                expiry_date = datetime.fromisoformat(expiry_time.replace('Z', '+00:00'))
                if expiry_date <= datetime.now():
                    add_log_message("Token is expired, attempting to refresh...")
                    refresh_result = refresh_youtube_token(token_data)
                    if refresh_result['success']:
                        token_data = refresh_result['token_data']
                        add_log_message("Token refreshed successfully")
                    else:
                        return jsonify({
                            'success': False, 
                            'error': f'Token expired and refresh failed: {refresh_result["error"]}. Please regenerate your token.',
                            'needs_regeneration': True
                        })
            except Exception as e:
                add_log_message(f"Error checking token expiry: {e}")
        
        # Generate token ID based on hash of token data
        token_hash = hashlib.md5(str(token_data).encode()).hexdigest()[:8]
        token_id = f"token_{token_hash}"
        
        # Save token securely
        os.makedirs(TOKENS_FOLDER, exist_ok=True)
        token_file_path = os.path.join(TOKENS_FOLDER, f"{token_id}.json")
        
        with open(token_file_path, 'w', encoding='utf-8') as f:
            json.dump(token_data, f, indent=2, ensure_ascii=False)
        
        # Store in memory for quick access
        youtube_tokens[token_id] = {
            'data': token_data,
            'uploaded_at': datetime.now().isoformat(),
            'file_path': token_file_path,
            'client_id': token_data.get('client_id', '')[:20] + '...',  # Partial for display
            'account': token_data.get('account', 'Unknown'),
            'scopes': token_data.get('scopes', []),
        }
        
        add_log_message(f'YouTube token uploaded and saved: {token_id}')
        
        return jsonify({
            'success': True,
            'token_id': token_id,
            'message': 'Token uploaded and saved successfully',
            'token_info': {
                'client_id_preview': youtube_tokens[token_id]['client_id'],
                'account': youtube_tokens[token_id]['account'],
                'scopes_count': len(youtube_tokens[token_id]['scopes']),
                'uploaded_at': youtube_tokens[token_id]['uploaded_at'],
                'expiry': token_data.get('expiry', 'Unknown')
            }
        })
        
    except Exception as e:
        logger.error(f"Error uploading YouTube token: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/youtube/fetch-metadata', methods=['POST'])
@login_required
def fetch_youtube_metadata():
    """Fetch video metadata from YouTube API using video IDs"""
    try:
        data = request.get_json()
        video_ids = data.get('video_ids', [])
        youtube_token_id = data.get('youtube_token_id')
        
        if not video_ids:
            return jsonify({'success': False, 'error': 'No video IDs provided'})
        
        if not youtube_token_id:
            return jsonify({'success': False, 'error': 'No YouTube token provided'})
        
        # Get YouTube service
        if youtube_token_id not in youtube_tokens:
            # Try to load from disk
            token_path = os.path.join(TOKENS_FOLDER, f"{youtube_token_id}.json")
            if os.path.exists(token_path):
                with open(token_path, 'r', encoding='utf-8') as f:
                    token_data = json.load(f)
                youtube_tokens[youtube_token_id] = {'data': token_data}
            else:
                return jsonify({'success': False, 'error': 'Token not found'})
        
        token_data = youtube_tokens[youtube_token_id]['data']
        youtube, credentials_obj = get_youtube_service(token_data)
        
        if not youtube:
            return jsonify({'success': False, 'error': 'Failed to create YouTube service'})
        
        # Fetch metadata
        stream_config = {
            'video_duration': data.get('video_duration', 3)
        }
        
        result = auto_fetch_youtube_metadata(youtube, video_ids, stream_config)
        
        if result['success']:
            return jsonify({
                'success': True,
                'playlist': result['playlist'],
                'count': result['count'],
                'message': f'Successfully fetched metadata for {result["count"]} videos'
            })
        else:
            return jsonify(result)
        
    except Exception as e:
        logger.error(f"Error fetching YouTube metadata: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/youtube/validate-ids', methods=['POST'])
@login_required
def validate_youtube_ids():
    """Validate YouTube video IDs"""
    try:
        data = request.get_json()
        video_ids = data.get('video_ids', [])
        
        if not video_ids:
            return jsonify({'success': False, 'error': 'No video IDs provided'})
        
        valid_ids = []
        invalid_ids = []
        
        for video_id in video_ids:
            video_id = video_id.strip()
            # Basic YouTube video ID validation (11 characters, alphanumeric + _ -)
            if len(video_id) == 11 and video_id.replace('_', '').replace('-', '').isalnum():
                valid_ids.append(video_id)
            else:
                invalid_ids.append(video_id)
        
        return jsonify({
            'success': True,
            'valid_ids': valid_ids,
            'invalid_ids': invalid_ids,
            'valid_count': len(valid_ids),
            'invalid_count': len(invalid_ids)
        })
        
    except Exception as e:
        logger.error(f"Error validating YouTube IDs: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/streams', methods=['GET', 'POST'])
@login_required
def manage_streams():
    """Get all streams or create a new stream"""
    if request.method == 'GET':
        # Return all streams with current status
        streams_list = []
        for stream_id, config in stream_configs.items():
            stream_data = {
                'id': stream_id,
                'name': config.get('name', 'Unknown Stream'),
                'stream_key': config.get('stream_key', '')[:10] + '...' if len(config.get('stream_key', '')) > 10 else config.get('stream_key', ''),
                'video_file': config.get('video_file', ''),
                'playlist_count': len(config.get('playlist', [])),
                'video_duration': config.get('video_duration', 0),
                'loop_enabled': config.get('repeat_all', True),
                'encoding_mode': config.get('encoding_mode', 'no_encoding'),
                'bitrate': config.get('bitrate', 'copy'),
                'active': config.get('active', False),
                'elapsed': config.get('elapsed', 0),
                'live_now': config.get('live_now', False),
                'repeat_all': config.get('repeat_all', False),
                'auto_reconnect': config.get('auto_reconnect', True),
                'has_youtube_token': bool(config.get('youtube_token_id')),
                'has_csv_titles': bool(config.get('csv_upload_id')),
                'current_video': config.get('current_video', ''),
                'progress': config.get('progress', 0),
                'retrying': config.get('retrying', False),
                'failed': config.get('failed', False),
                'desktop_style': True  # Flag untuk menandai desktop-style streaming
            }
            streams_list.append(stream_data)
        
        return jsonify({'success': True, 'streams': streams_list})
    
    elif request.method == 'POST':
        # Create new stream with desktop-style configuration
        try:
            data = request.get_json()
            
            # Generate unique stream ID
            stream_id = f"stream_{int(time.time())}_{len(stream_configs)}"
            
            # Get YouTube token
            youtube_token_data = None
            youtube_token_id = None
            
            # Check if token ID is provided
            if 'youtube_token_id' in data and data['youtube_token_id']:
                youtube_token_id = data['youtube_token_id']
                token_path = os.path.join(TOKENS_FOLDER, f"{youtube_token_id}.json")
                
                if os.path.exists(token_path):
                    with open(token_path, 'r', encoding='utf-8') as f:
                        youtube_token_data = json.load(f)
                else:
                    return jsonify({'success': False, 'error': 'Token not found'})
            
            # Process playlist with custom titles
            playlist = data.get('playlist', [])
            processed_playlist = []
            
            for item in playlist:
                processed_item = {
                    'title': item.get('title', ''),
                    'video': item.get('video', ''),
                    'thumbnail': item.get('thumbnail', ''),
                    'duration': item.get('duration', 0),
                    'video_id': item.get('video_id', ''),
                    'thumbnail_id': item.get('thumbnail_id', ''),
                    'custom_description': item.get('custom_description', ''),
                    'status': 'ready'
                }
                processed_playlist.append(processed_item)
            
            # Create stream configuration with desktop-style settings
            stream_config = {
                'id': stream_id,
                'name': data.get('name', 'Desktop-Style Stream'),
                'stream_key': data.get('stream_key', ''),
                'playlist': processed_playlist,
                'video_duration': data.get('video_duration', 0),  # Default 0 untuk infinite
                'start_time': data.get('start_time', ''),
                'encoding_mode': data.get('encoding_mode', 'no_encoding'),  # Default no_encoding seperti desktop
                'bitrate': data.get('bitrate', 'copy'),  # Default copy seperti desktop
                'live_now': data.get('live_now', True),  # Default true untuk desktop-style
                'repeat_all': True,  # Always true untuk desktop-style stability
                'auto_reconnect': True,  # Always true untuk desktop-style
                'auto_upload_thumbnails': data.get('auto_upload_thumbnails', False),
                'youtube_token_id': youtube_token_id,
                'description_template': data.get('description_template', ''),
                'privacy_setting': 'public',
                'stream_type': 'desktop_style',
                'desktop_style': True,  # Flag desktop-style
                'active': False,
                'elapsed': 0,
                'progress': 0,
                'retrying': False,
                'failed': False,
                'created_at': datetime.now().isoformat()
            }
            
            # Set video_file to first video in playlist if available
            if stream_config['playlist']:
                stream_config['video_file'] = stream_config['playlist'][0]['video']
            
            # Save stream configuration
            stream_configs[stream_id] = stream_config
            save_stream_configs()
            
            add_log_message(f'🚀 Desktop-style stream created: {data.get("name", "Unknown")} with {len(processed_playlist)} videos')
            
            return jsonify({
                'success': True, 
                'stream_id': stream_id,
                'message': f'Desktop-style stream created with {len(processed_playlist)} videos',
                'has_token': bool(youtube_token_id),
                'playlist_count': len(processed_playlist),
                'desktop_style': True
            })
            
        except Exception as e:
            logger.error(f"Error creating desktop-style stream: {e}")
            return jsonify({'success': False, 'error': str(e)})

@app.route('/api/streams/<stream_id>', methods=['DELETE', 'PUT'])
@login_required
def manage_single_stream(stream_id):
    """Delete or update a stream"""
    if request.method == 'DELETE':
        try:
            if stream_id not in stream_configs:
                return jsonify({'success': False, 'error': 'Stream not found'})
            
            # Stop stream if active
            if stream_configs[stream_id].get('active', False):
                stop_stream(stream_id)
            
            # Remove from configurations
            stream_name = stream_configs[stream_id].get('name', 'Unknown')
            del stream_configs[stream_id]
            save_stream_configs()
            
            add_log_message(f'🗑️ Desktop-style stream deleted: {stream_name}')
            
            return jsonify({'success': True})
            
        except Exception as e:
            logger.error(f"Error deleting desktop-style stream: {e}")
            return jsonify({'success': False, 'error': str(e)})
    
    elif request.method == 'PUT':
        try:
            if stream_id not in stream_configs:
                return jsonify({'success': False, 'error': 'Stream not found'})
            
            data = request.get_json()
            current_config = stream_configs[stream_id]
            
            # Check if stream is currently active
            if current_config.get('active', False):
                return jsonify({'success': False, 'error': 'Cannot edit active stream. Please stop it first.'})
            
            # Update configuration with desktop-style defaults
            if 'name' in data:
                current_config['name'] = data['name']
            if 'stream_key' in data and data['stream_key']:
                current_config['stream_key'] = data['stream_key']
            if 'video_duration' in data:
                current_config['video_duration'] = data['video_duration']
            if 'live_now' in data:
                current_config['live_now'] = data['live_now']
            if 'repeat_all' in data:
                current_config['repeat_all'] = data['repeat_all']
            if 'auto_reconnect' in data:
                current_config['auto_reconnect'] = data['auto_reconnect']
            
            # Ensure desktop-style settings
            current_config['desktop_style'] = True
            current_config['repeat_all'] = True  # Always true for stability
            current_config['updated_at'] = datetime.now().isoformat()
            
            # Save configurations
            save_stream_configs()
            
            add_log_message(f'📝 Desktop-style stream updated: {current_config["name"]}')
            
            return jsonify({'success': True, 'message': 'Desktop-style stream updated successfully'})
            
        except Exception as e:
            logger.error(f"Error updating desktop-style stream: {e}")
            return jsonify({'success': False, 'error': str(e)})

@app.route('/api/streams/<stream_id>/start', methods=['POST'])
@login_required
def start_desktop_style_stream(stream_id):
    """Start stream menggunakan desktop-style loop yang stabil"""
    try:
        if stream_id not in stream_configs:
            return jsonify({'success': False, 'error': 'Stream not found'})
        
        config = stream_configs[stream_id]
        
        if config.get('active', False):
            return jsonify({'success': False, 'error': 'Stream already active'})
        
        # Reset stop flag
        stop_flags[stream_id] = False
        
        # Force desktop-style settings untuk stability
        config['repeat_all'] = True  # Always repeat untuk stability
        config['desktop_style'] = True
        config['auto_reconnect'] = True
        
        # Start status update thread
        if stream_id not in status_threads or not status_threads[stream_id].is_alive():
            status_threads[stream_id] = threading.Thread(target=update_stream_status, args=(stream_id,))
            status_threads[stream_id].daemon = True
            status_threads[stream_id].start()
        
        # Start DESKTOP-STYLE streaming thread
        stream_thread = threading.Thread(target=start_stream_thread_stable_desktop_version, args=(stream_id, config))
        stream_thread.daemon = True
        stream_thread.start()
        
        add_log_message(f'🚀 Desktop-style stream started: {config["name"]}')
        
        return jsonify({
            'success': True, 
            'message': f'🚀 Desktop-style stream started: {config["name"]}',
            'desktop_mode': True
        })
        
    except Exception as e:
        logger.error(f"Error starting desktop-style stream: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/streams/<stream_id>/stop', methods=['POST'])
@login_required
def stop_single_stream(stream_id):
    """Stop a specific stream"""
    try:
        if stream_id not in stream_configs:
            return jsonify({'success': False, 'error': 'Stream not found'})
        
        stop_stream(stream_id)
        save_stream_configs()
        
        return jsonify({'success': True, 'message': f'⏹️ Desktop-style stream stopped: {stream_configs[stream_id]["name"]}'})
        
    except Exception as e:
        logger.error(f"Error stopping desktop-style stream: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/streams/start-all', methods=['POST'])
@login_required
def start_all_streams():
    """Start all configured streams"""
    try:
        started_count = 0
        for stream_id, config in stream_configs.items():
            if not config.get('active', False):
                # Reset stop flag
                stop_flags[stream_id] = False
                
                # Force desktop-style settings
                config['repeat_all'] = True
                config['desktop_style'] = True
                
                # Start status update thread
                if stream_id not in status_threads or not status_threads[stream_id].is_alive():
                    status_threads[stream_id] = threading.Thread(target=update_stream_status, args=(stream_id,))
                    status_threads[stream_id].daemon = True
                    status_threads[stream_id].start()
                
                # Start streaming thread
                stream_thread = threading.Thread(target=start_stream_thread_stable_desktop_version, args=(stream_id, config))
                stream_thread.daemon = True
                stream_thread.start()
                
                started_count += 1
                time.sleep(1)  # Small delay between starts
        
        add_log_message(f'🚀 Started {started_count} desktop-style streams')
        
        return jsonify({'success': True, 'message': f'🚀 Started {started_count} desktop-style streams'})
        
    except Exception as e:
        logger.error(f"Error starting all desktop-style streams: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/streams/stop-all', methods=['POST'])
@login_required
def stop_all_streams():
    """Stop all active streams"""
    try:
        stopped_count = 0
        for stream_id in list(stream_configs.keys()):
            if stream_configs[stream_id].get('active', False):
                stop_stream(stream_id)
                stopped_count += 1
        
        save_stream_configs()
        add_log_message(f'⏹️ Stopped {stopped_count} desktop-style streams')
        
        return jsonify({'success': True, 'message': f'⏹️ Stopped {stopped_count} desktop-style streams'})
        
    except Exception as e:
        logger.error(f"Error stopping all desktop-style streams: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/videos/<video_id>', methods=['DELETE'])
@login_required
def delete_video(video_id):
    """Delete a specific video by ID"""
    try:
        # Find video by ID (hash of filename)
        if not os.path.exists(VIDEO_FOLDER):
            return jsonify({'success': False, 'error': 'Video folder not found'})
        
        video_file = None
        for filename in os.listdir(VIDEO_FOLDER):
            if allowed_file(filename, 'video'):
                file_id = hashlib.md5(filename.encode()).hexdigest()
                if file_id == video_id:
                    video_file = filename
                    break
        
        if not video_file:
            return jsonify({'success': False, 'error': 'Video not found'})
        
        # Delete video file
        video_path = os.path.join(VIDEO_FOLDER, video_file)
        if os.path.exists(video_path):
            os.remove(video_path)
            add_log_message(f'Video deleted: {video_file}')
        
        # Also delete associated thumbnail if exists
        video_name = os.path.splitext(video_file)[0].lower()
        if os.path.exists(THUMBNAIL_FOLDER):
            for thumb_file in os.listdir(THUMBNAIL_FOLDER):
                if allowed_file(thumb_file, 'image'):
                    thumb_name = os.path.splitext(thumb_file)[0].lower()
                    if thumb_name == video_name or thumb_name.startswith(video_name):
                        thumb_path = os.path.join(THUMBNAIL_FOLDER, thumb_file)
                        try:
                            os.remove(thumb_path)
                            add_log_message(f'Associated thumbnail deleted: {thumb_file}')
                        except:
                            pass
                        break
        
        return jsonify({'success': True, 'message': f'Video {video_file} deleted successfully'})
        
    except Exception as e:
        logger.error(f"Error deleting video: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/thumbnails/<thumbnail_id>', methods=['DELETE'])
@login_required
def delete_thumbnail(thumbnail_id):
    """Delete a specific thumbnail by ID"""
    try:
        # Find thumbnail by ID (hash of filename)
        if not os.path.exists(THUMBNAIL_FOLDER):
            return jsonify({'success': False, 'error': 'Thumbnail folder not found'})
        
        thumbnail_file = None
        for filename in os.listdir(THUMBNAIL_FOLDER):
            if allowed_file(filename, 'image'):
                file_id = hashlib.md5(filename.encode()).hexdigest()
                if file_id == thumbnail_id:
                    thumbnail_file = filename
                    break
        
        if not thumbnail_file:
            return jsonify({'success': False, 'error': 'Thumbnail not found'})
        
        # Delete thumbnail file
        thumbnail_path = os.path.join(THUMBNAIL_FOLDER, thumbnail_file)
        if os.path.exists(thumbnail_path):
            os.remove(thumbnail_path)
            add_log_message(f'Thumbnail deleted: {thumbnail_file}')
        
        return jsonify({'success': True, 'message': f'Thumbnail {thumbnail_file} deleted successfully'})
        
    except Exception as e:
        logger.error(f"Error deleting thumbnail: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/system/status')
@login_required
def get_system_status():
    """Get enhanced system status and health"""
    try:
        # Check FFmpeg
        ffmpeg_status = test_ffmpeg_installation()
        
        # Check disk space
        try:
            total, used, free = shutil.disk_usage(BASE_DIR)
            disk_usage = {
                'total': total // (1024**3),  # GB
                'used': used // (1024**3),
                'free': free // (1024**3),
                'usage_percent': round((used / total) * 100, 2)
            }
        except Exception as e:
            logger.error(f"Error getting disk usage: {e}")
            disk_usage = {
                'total': 0,
                'used': 0,
                'free': 0,
                'usage_percent': 0
            }
        
        # Check folder sizes
        video_folder_size = get_folder_size(VIDEO_FOLDER)
        thumbnail_folder_size = get_folder_size(THUMBNAIL_FOLDER)
        
        # Get active streams count
        active_streams_count = len([s for s in stream_configs.values() if s.get('active', False)])
        total_streams_count = len(stream_configs)
        
        # Get video and thumbnail counts
        total_videos = 0
        if os.path.exists(VIDEO_FOLDER):
            total_videos = len([f for f in os.listdir(VIDEO_FOLDER) 
                              if os.path.isfile(os.path.join(VIDEO_FOLDER, f)) and allowed_file(f, 'video')])
        
        total_thumbnails = 0
        if os.path.exists(THUMBNAIL_FOLDER):
            total_thumbnails = len([f for f in os.listdir(THUMBNAIL_FOLDER) 
                                  if os.path.isfile(os.path.join(THUMBNAIL_FOLDER, f)) and allowed_file(f, 'image')])
        
        # Desktop compatibility check
        desktop_compatibility = True
        desktop_message = "Desktop-style loop ready"
        
        # Return system status
        return jsonify({
            'success': True,
            'system': {
                'uptime': round(time.time() - app.start_time, 2),
                'ffmpeg': ffmpeg_status,
                'disk_usage': disk_usage,
                'folder_sizes': {
                    'videos': video_folder_size,
                    'thumbnails': thumbnail_folder_size
                },
                'active_streams': active_streams_count,
                'total_streams': total_streams_count,
                'total_videos': total_videos,
                'total_thumbnails': total_thumbnails,
                'desktop_style': {
                    'compatible': desktop_compatibility,
                    'message': desktop_message
                }
            }
        })
    except Exception as e:
        logger.error(f"Error getting system status: {e}")
        return jsonify({
            'success': False,
            'error': str(e),
            'system': {
                'uptime': 0,
                'ffmpeg': {'success': False, 'error': 'Failed to check FFmpeg'},
                'disk_usage': {'total': 0, 'used': 0, 'free': 0, 'usage_percent': 0},
                'folder_sizes': {'videos': 0, 'thumbnails': 0},
                'active_streams': 0,
                'total_streams': 0,
                'total_videos': 0,
                'total_thumbnails': 0,
                'desktop_style': {'compatible': False, 'message': 'System error'}
            }
        })

@app.route('/api/auto-match', methods=['POST'])
@login_required
def auto_match_thumbnails_api():
    """Auto-match thumbnails with videos"""
    try:
        data = request.get_json()
        video_ids = data.get('video_ids', [])
        
        matched_count = 0
        total_videos = len(video_ids)
        
        if os.path.exists(VIDEO_FOLDER) and os.path.exists(THUMBNAIL_FOLDER):
            videos = [f for f in os.listdir(VIDEO_FOLDER) if allowed_file(f, 'video')]
            thumbnails = [f for f in os.listdir(THUMBNAIL_FOLDER) if allowed_file(f, 'image')]
            
            for video_id in video_ids:
                # Find video by ID
                video_file = None
                for v in videos:
                    v_id = hashlib.md5(v.encode()).hexdigest()
                    if v_id == video_id:
                        video_file = v
                        break
                
                if video_file:
                    video_name = os.path.splitext(video_file)[0]
                    for thumbnail in thumbnails:
                        thumbnail_name = os.path.splitext(thumbnail)[0]
                        if video_name.lower() == thumbnail_name.lower() or thumbnail_name.lower().startswith(video_name.lower()):
                            matched_count += 1
                            break
        
        return jsonify({
            'success': True,
            'matched_count': matched_count,
            'total_videos': total_videos
        })
    except Exception as e:
        logger.error(f"Error in auto-match: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/files/delete', methods=['POST'])
@login_required
def delete_files_batch():
    """Delete multiple files at once"""
    try:
        data = request.get_json()
        video_ids = data.get('video_ids', [])
        thumbnail_ids = data.get('thumbnail_ids', [])
        
        deleted_count = 0
        
        # Delete videos
        for video_id in video_ids:
            if os.path.exists(VIDEO_FOLDER):
                for filename in os.listdir(VIDEO_FOLDER):
                    if allowed_file(filename, 'video'):
                        file_id = hashlib.md5(filename.encode()).hexdigest()
                        if file_id == video_id:
                            file_path = os.path.join(VIDEO_FOLDER, filename)
                            if os.path.exists(file_path):
                                os.remove(file_path)
                                deleted_count += 1
                                
                                # Also delete associated thumbnail if exists
                                video_name = os.path.splitext(filename)[0].lower()
                                if os.path.exists(THUMBNAIL_FOLDER):
                                    for thumb_file in os.listdir(THUMBNAIL_FOLDER):
                                        if allowed_file(thumb_file, 'image'):
                                            thumb_name = os.path.splitext(thumb_file)[0].lower()
                                            if thumb_name == video_name or thumb_name.startswith(video_name):
                                                thumb_path = os.path.join(THUMBNAIL_FOLDER, thumb_file)
                                                try:
                                                    os.remove(thumb_path)
                                                except:
                                                    pass
                                            break
                            break
        
        # Delete thumbnails
        for thumbnail_id in thumbnail_ids:
            if os.path.exists(THUMBNAIL_FOLDER):
                for filename in os.listdir(THUMBNAIL_FOLDER):
                    if allowed_file(filename, 'image'):
                        file_id = hashlib.md5(filename.encode()).hexdigest()
                        if file_id == thumbnail_id:
                            file_path = os.path.join(THUMBNAIL_FOLDER, filename)
                            if os.path.exists(file_path):
                                os.remove(file_path)
                                deleted_count += 1
                            break
        
        add_log_message(f'Batch deleted {deleted_count} files')
        
        return jsonify({
            'success': True,
            'deleted_count': deleted_count
        })
    except Exception as e:
        logger.error(f"Error in batch delete: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/test-ffmpeg')
@login_required
def test_ffmpeg():
    """Test FFmpeg installation"""
    result = test_ffmpeg_installation()
    return jsonify(result)

@app.route('/api/youtube/live-status/<stream_id>', methods=['GET'])
@login_required
def get_youtube_live_status(stream_id):
    """Get the status of a YouTube live stream"""
    try:
        if stream_id not in live_video_ids:
            return jsonify({'success': False, 'error': 'No active YouTube live stream for this stream ID'})
        
        video_id = live_video_ids[stream_id]
        
        # Get YouTube service
        if stream_id not in stream_configs:
            return jsonify({'success': False, 'error': 'Stream configuration not found'})
        
        config = stream_configs[stream_id]
        youtube_token_id = config.get('youtube_token_id')
        
        if not youtube_token_id or youtube_token_id not in youtube_tokens:
            return jsonify({'success': False, 'error': 'YouTube token not found'})
        
        token_data = youtube_tokens[youtube_token_id]['data']
        youtube, credentials_obj = get_youtube_service(token_data)
        
        if not youtube:
            return jsonify({'success': False, 'error': 'Failed to create YouTube service'})
        
        # Get live stream details
        request = youtube.liveBroadcasts().list(
            part="snippet,status",
            id=video_id
        )
        response = request.execute()
        
        if not response.get('items'):
            return jsonify({'success': False, 'error': 'Live broadcast not found'})
        
        broadcast = response['items'][0]
        status = broadcast.get('status', {}).get('lifeCycleStatus', 'unknown')
        
        return jsonify({
            'success': True,
            'video_id': video_id,
            'status': status,
            'title': broadcast.get('snippet', {}).get('title', ''),
            'description': broadcast.get('snippet', {}).get('description', ''),
            'published_at': broadcast.get('snippet', {}).get('publishedAt', ''),
            'scheduled_start_time': broadcast.get('snippet', {}).get('scheduledStartTime', ''),
            'actual_start_time': broadcast.get('snippet', {}).get('actualStartTime', ''),
            'actual_end_time': broadcast.get('snippet', {}).get('actualEndTime', '')
        })
        
    except Exception as e:
        logger.error(f"Error getting YouTube live status: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/youtube/end-live/<stream_id>', methods=['POST'])
@login_required
def end_youtube_live_stream(stream_id):
    """End a YouTube live stream"""
    try:
        if stream_id not in live_video_ids:
            return jsonify({'success': False, 'error': 'No active YouTube live stream for this stream ID'})
        
        video_id = live_video_ids[stream_id]
        
        # Get YouTube service
        if stream_id not in stream_configs:
            return jsonify({'success': False, 'error': 'Stream configuration not found'})
        
        config = stream_configs[stream_id]
        youtube_token_id = config.get('youtube_token_id')
        
        if not youtube_token_id or youtube_token_id not in youtube_tokens:
            return jsonify({'success': False, 'error': 'YouTube token not found'})
        
        token_data = youtube_tokens[youtube_token_id]['data']
        youtube, credentials_obj = get_youtube_service(token_data)
        
        if not youtube:
            return jsonify({'success': False, 'error': 'Failed to create YouTube service'})
        
        # Transition the broadcast to complete state
        request = youtube.liveBroadcasts().transition(
            part="status",
            broadcastStatus="complete",
            id=video_id
        )
        response = request.execute()
        
        add_log_message(f'YouTube live stream ended: {video_id}')
        
        return jsonify({
            'success': True,
            'message': 'YouTube live stream ended successfully',
            'video_id': video_id
        })
        
    except Exception as e:
        logger.error(f"Error ending YouTube live stream: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/youtube/test-token/<token_id>', methods=['GET'])
@login_required
def test_youtube_token(token_id):
    """Test if YouTube token is valid and has required permissions"""
    try:
        if token_id not in youtube_tokens:
            # Try to load from disk
            token_path = os.path.join(TOKENS_FOLDER, f"{token_id}.json")
            if os.path.exists(token_path):
                with open(token_path, 'r', encoding='utf-8') as f:
                    token_data = json.load(f)
                youtube_tokens[token_id] = {'data': token_data}
            else:
                return jsonify({'success': False, 'error': 'Token not found'})
        
        token_data = youtube_tokens[token_id]['data']
        youtube, credentials_obj = get_youtube_service(token_data)
        
        if not youtube:
            return jsonify({'success': False, 'error': 'Failed to create YouTube service'})
        
        # Test API access by trying to get channel info
        try:
            request = youtube.channels().list(
                part="snippet",
                mine=True
            )
            response = request.execute()
            
            if response.get('items'):
                channel = response['items'][0]
                channel_title = channel.get('snippet', {}).get('title', 'Unknown Channel')
                
                # Check if we can create live broadcasts
                try:
                    # Try to get a list of live broadcasts to check permission
                    live_request = youtube.liveBroadcasts().list(
                        part="id",
                        broadcastType="all",
                        maxResults=1
                    )
                    live_response = live_request.execute()
                    
                    return jsonify({
                        'success': True,
                        'message': 'Token is valid and has required permissions',
                        'channel': channel_title,
                        'can_create_live': True
                    })
                except HttpError as e:
                    error_details = json.loads(e.content.decode())
                    error_message = error_details.get('error', {}).get('message', str(e))
                    
                    if 'forbidden' in error_message.lower() or 'insufficientPermissions' in error_message:
                        return jsonify({
                            'success': False,
                            'error': 'Token does not have permission to create live broadcasts',
                            'channel': channel_title,
                            'can_create_live': False
                        })
                    else:
                        return jsonify({
                            'success': False,
                            'error': f'Error checking live broadcast permissions: {error_message}',
                            'channel': channel_title,
                            'can_create_live': False
                        })
            else:
                return jsonify({'success': False, 'error': 'No channel found'})
        except HttpError as e:
            error_details = json.loads(e.content.decode())
            error_message = error_details.get('error', {}).get('message', str(e))
            return jsonify({'success': False, 'error': f'YouTube API error: {error_message}'})
        
    except Exception as e:
        logger.error(f"Error testing YouTube token: {e}")
        return jsonify({'success': False, 'error': str(e)})

# Google Drive API Routes
@app.route('/api/settings/gdrive-api-key', methods=['GET', 'POST'])
@login_required
def manage_gdrive_api_key():
    """Manage Google Drive API key"""
    if request.method == 'GET':
        # Check if API key exists
        api_key_file = os.path.join(BASE_DIR, 'gdrive_api_key.json')
        
        if os.path.exists(api_key_file):
            try:
                with open(api_key_file, 'r') as f:
                    api_key_data = json.load(f)
                return jsonify({
                    'success': True,
                    'has_api_key': True,
                    'api_key': api_key_data.get('api_key', '')
                })
            except Exception as e:
                logger.error(f"Error reading API key: {e}")
                return jsonify({
                    'success': False,
                    'has_api_key': False,
                    'error': str(e)
                })
        else:
            return jsonify({
                'success': True,
                'has_api_key': False
            })
    
    elif request.method == 'POST':
        try:
            data = request.get_json()
            api_key = data.get('api_key', '').strip()
            
            if not api_key:
                return jsonify({
                    'success': False,
                    'error': 'API key is required'
                })
            
            # Save API key
            api_key_file = os.path.join(BASE_DIR, 'gdrive_api_key.json')
            with open(api_key_file, 'w') as f:
                json.dump({'api_key': api_key}, f)
            
            add_log_message('Google Drive API key saved')
            
            return jsonify({
                'success': True,
                'message': 'API key saved successfully'
            })
            
        except Exception as e:
            logger.error(f"Error saving API key: {e}")
            return jsonify({
                'success': False,
                'error': str(e)
            })

@app.route('/api/gdrive/import-url', methods=['POST'])
@login_required
def import_from_gdrive_url():
    """Import file from Google Drive using URL"""
    try:
        data = request.get_json()
        url = data.get('url', '').strip()
        method = data.get('method', 'api')  # 'api' or 'direct'
        auto_thumbnail = data.get('auto_thumbnail', False)
        auto_optimize = data.get('auto_optimize', False)
        auto_match = data.get('auto_match', False)
        
        if not url:
            return jsonify({
                'success': False,
                'error': 'URL is required'
            })
        
        # Extract file ID from URL
        file_id = extract_gdrive_id(url)
        
        if not file_id:
            return jsonify({
                'success': False,
                'error': 'Invalid Google Drive URL format'
            })
        
        # Get Drive service
        drive_service, error = get_gdrive_service()
        
        if error:
            return jsonify({
                'success': False,
                'error': f"Failed to initialize Drive service: {error}"
            })
        
        # Get file metadata
        try:
            file_metadata = drive_service.files().get(
                fileId=file_id,
                fields='id,name,mimeType,size,webViewLink'
            ).execute()
            
            file_name = file_metadata.get('name', 'unknown_file')
            mime_type = file_metadata.get('mimeType', '')
            file_size = int(file_metadata.get('size', 0))
            
            # Check if file is too large
            if file_size > MAX_FILE_SIZE:
                return jsonify({
                    'success': False,
                    'error': f'File too large ({file_size / (1024*1024):.1f}MB > {MAX_FILE_SIZE / (1024*1024):.1f}MB)'
                })
            
            # Determine file type
            is_video = any(file_name.lower().endswith(f'.{ext}') for ext in ALLOWED_VIDEO_EXTENSIONS)
            is_image = any(file_name.lower().endswith(f'.{ext}') for ext in ALLOWED_IMAGE_EXTENSIONS)
            
            if not (is_video or is_image):
                return jsonify({
                    'success': False,
                    'error': 'Unsupported file type'
                })
            
            # Download file
            drive_request = drive_service.files().get_media(fileId=file_id)
            file_content = io.BytesIO()
            downloader = MediaIoBaseDownload(file_content, drive_request)
            done = False
            
            while not done:
                status, done = downloader.next_chunk()
                # Progress can be tracked here if needed
            
            file_content.seek(0)
            
            # Save file
            if is_video:
                save_dir = VIDEO_FOLDER
                file_type = 'video'
            else:
                save_dir = THUMBNAIL_FOLDER
                file_type = 'image'
            
            # Secure filename
            safe_filename = secure_filename(file_name)
            file_path = os.path.join(save_dir, safe_filename)
            
            # Handle duplicate filenames
            counter = 1
            while os.path.exists(file_path):
                name, ext = os.path.splitext(safe_filename)
                safe_filename = f"{name}_{counter}{ext}"
                file_path = os.path.join(save_dir, safe_filename)
                counter += 1
            
            # Save the file
            with open(file_path, 'wb') as f:
                f.write(file_content.getvalue())
            
            add_log_message(f'Imported {file_type} from Google Drive: {safe_filename}')
            
            # Auto-generate thumbnail for videos if enabled
            thumbnail_generated = False
            thumbnail_filename = None
            
            if is_video and auto_thumbnail:
                base_name = os.path.splitext(safe_filename)[0]
                thumbnail_filename = f"{base_name}.jpg"
                thumbnail_path = os.path.join(THUMBNAIL_FOLDER, thumbnail_filename)
                
                if not os.path.exists(thumbnail_path):
                    if generate_thumbnail(file_path, thumbnail_path):
                        thumbnail_generated = True
                        add_log_message(f'Auto-generated thumbnail: {thumbnail_filename}')
            
            # Auto-match thumbnails if enabled
            if auto_match:
                matched_count = auto_match_thumbnails()
                if matched_count > 0:
                    add_log_message(f'Auto-matched {matched_count} thumbnails')
            
            return jsonify({
                'success': True,
                'message': f'Successfully imported {file_type}: {safe_filename}',
                'filename': safe_filename,
                'file_type': file_type,
                'file_size': file_size,
                'thumbnail_generated': thumbnail_generated,
                'thumbnail_filename': thumbnail_filename
            })
            
        except HttpError as e:
            # Handle HTML response (like Google's "Sorry..." page)
            if hasattr(e, 'content') and isinstance(e.content, bytes):
                try:
                    # Try to decode as JSON first
                    error_details = json.loads(e.content.decode())
                    error_message = error_details.get('error', {}).get('message', str(e))
                except json.JSONDecodeError:
                    # If not JSON, check if it's HTML
                    content_str = e.content.decode()
                    if 'We\'re sorry...' in content_str or 'automated queries' in content_str:
                        error_message = 'Google has detected automated queries. Please try again later or use a different API key.'
                    else:
                        error_message = f'Google Drive API error: {str(e)}'
            else:
                error_details = json.loads(e.content.decode())
                error_message = error_details.get('error', {}).get('message', str(e))
            
            if 'file not found' in error_message.lower():
                return jsonify({
                    'success': False,
                    'error': 'File not found. Make sure the file is shared with "Anyone with the link can view".'
                })
            elif 'access denied' in error_message.lower():
                return jsonify({
                    'success': False,
                    'error': 'Access denied. Check your API key permissions and file sharing settings.'
                })
            else:
                return jsonify({
                    'success': False,
                    'error': error_message
                })
                
    except Exception as e:
        logger.error(f"Error importing from Google Drive: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        })

@app.route('/api/gdrive/import-folder', methods=['POST'])
@login_required
def import_gdrive_folder():
    """Import all valid media files from a Google Drive folder"""
    try:
        data = request.get_json()
        url = data.get('url', '').strip()
        auto_thumbnail = data.get('auto_thumbnail', False)
        auto_optimize = data.get('auto_optimize', False)
        auto_match = data.get('auto_match', False)
        
        if not url:
            return jsonify({
                'success': False,
                'error': 'URL is required'
            })
        
        # Extract folder ID from URL
        folder_id = extract_gdrive_id(url)
        
        if not folder_id:
            return jsonify({
                'success': False,
                'error': 'Invalid Google Drive URL format'
            })
        
        # Get Drive service
        drive_service, error = get_gdrive_service()
        
        if error:
            return jsonify({
                'success': False,
                'error': f"Failed to initialize Drive service: {error}"
            })
        
        # Get all files in the folder
        try:
            # First, verify it's a folder
            folder_metadata = drive_service.files().get(
                fileId=folder_id,
                fields='id,name,mimeType'
            ).execute()
            
            if folder_metadata.get('mimeType') != 'application/vnd.google-apps.folder':
                return jsonify({
                    'success': False,
                    'error': 'URL is not a folder'
                })
            
            # Get all files in the folder
            results = drive_service.files().list(
                q=f"'{folder_id}' in parents",
                fields="files(id,name,mimeType,size)",
                pageSize=100
            ).execute()
            
            files = results.get('files', [])
            
            if not files:
                return jsonify({
                    'success': False,
                    'error': 'No files found in the folder'
                })
            
            # Process each file
            imported_files = []
            failed_files = []
            
            for file_meta in files:
                file_id = file_meta.get('id')
                file_name = file_meta.get('name', 'unknown_file')
                mime_type = file_meta.get('mimeType', '')
                file_size = int(file_meta.get('size', 0))
                
                # Skip Google Docs/Sheets/Slides (they need to be exported)
                if mime_type.startswith('application/vnd.google-apps'):
                    failed_files.append({
                        'filename': file_name,
                        'error': 'Google Docs/Sheets/Slides not supported'
                    })
                    continue
                
                # Check if file is too large
                if file_size > MAX_FILE_SIZE:
                    failed_files.append({
                        'filename': file_name,
                        'error': f'File too large ({file_size / (1024*1024):.1f}MB)'
                    })
                    continue
                
                # Determine file type
                is_video = any(file_name.lower().endswith(f'.{ext}') for ext in ALLOWED_VIDEO_EXTENSIONS)
                is_image = any(file_name.lower().endswith(f'.{ext}') for ext in ALLOWED_IMAGE_EXTENSIONS)
                
                if not (is_video or is_image):
                    failed_files.append({
                        'filename': file_name,
                        'error': 'Unsupported file type'
                    })
                    continue
                
                try:
                    # Download file
                    drive_request = drive_service.files().get_media(fileId=file_id)
                    file_content = io.BytesIO()
                    downloader = MediaIoBaseDownload(file_content, drive_request)
                    done = False
                    
                    while not done:
                        status, done = downloader.next_chunk()
                    
                    file_content.seek(0)
                    
                    # Save file
                    if is_video:
                        save_dir = VIDEO_FOLDER
                        file_type = 'video'
                    else:
                        save_dir = THUMBNAIL_FOLDER
                        file_type = 'image'
                    
                    # Secure filename
                    safe_filename = secure_filename(file_name)
                    file_path = os.path.join(save_dir, safe_filename)
                    
                    # Handle duplicate filenames
                    counter = 1
                    while os.path.exists(file_path):
                        name, ext = os.path.splitext(safe_filename)
                        safe_filename = f"{name}_{counter}{ext}"
                        file_path = os.path.join(save_dir, safe_filename)
                        counter += 1
                    
                    # Save the file
                    with open(file_path, 'wb') as f:
                        f.write(file_content.getvalue())
                    
                    # Auto-generate thumbnail for videos if enabled
                    thumbnail_generated = False
                    thumbnail_filename = None
                    
                    if is_video and auto_thumbnail:
                        base_name = os.path.splitext(safe_filename)[0]
                        thumbnail_filename = f"{base_name}.jpg"
                        thumbnail_path = os.path.join(THUMBNAIL_FOLDER, thumbnail_filename)
                        
                        if not os.path.exists(thumbnail_path):
                            if generate_thumbnail(file_path, thumbnail_path):
                                thumbnail_generated = True
                    
                    imported_files.append({
                        'filename': safe_filename,
                        'file_type': file_type,
                        'file_size': file_size,
                        'thumbnail_generated': thumbnail_generated,
                        'thumbnail_filename': thumbnail_filename
                    })
                    
                except HttpError as e:
                    # Handle HTML response (like Google's "Sorry..." page)
                    if hasattr(e, 'content') and isinstance(e.content, bytes):
                        try:
                            # Try to decode as JSON first
                            error_details = json.loads(e.content.decode())
                            error_message = error_details.get('error', {}).get('message', str(e))
                        except json.JSONDecodeError:
                            # If not JSON, check if it's HTML
                            content_str = e.content.decode()
                            if 'We\'re sorry...' in content_str or 'automated queries' in content_str:
                                error_message = 'Google has detected automated queries. Please try again later or use a different API key.'
                            else:
                                error_message = f'Google Drive API error: {str(e)}'
                    else:
                        error_details = json.loads(e.content.decode())
                        error_message = error_details.get('error', {}).get('message', str(e))
                    
                    failed_files.append({
                        'filename': file_name,
                        'error': error_message
                    })
                except Exception as e:
                    failed_files.append({
                        'filename': file_name,
                        'error': str(e)
                    })
            
            # Auto-match thumbnails if enabled
            if auto_match and imported_files:
                matched_count = auto_match_thumbnails()
                if matched_count > 0:
                    add_log_message(f'Auto-matched {matched_count} thumbnails')
            
            add_log_message(f'Imported {len(imported_files)} files from Google Drive folder')
            
            return jsonify({
                'success': True,
                'imported_files': imported_files,
                'failed_files': failed_files,
                'message': f'Successfully imported {len(imported_files)} files'
            })
            
        except HttpError as e:
            # Handle HTML response (like Google's "Sorry..." page)
            if hasattr(e, 'content') and isinstance(e.content, bytes):
                try:
                    # Try to decode as JSON first
                    error_details = json.loads(e.content.decode())
                    error_message = error_details.get('error', {}).get('message', str(e))
                except json.JSONDecodeError:
                    # If not JSON, check if it's HTML
                    content_str = e.content.decode()
                    if 'We\'re sorry...' in content_str or 'automated queries' in content_str:
                        error_message = 'Google has detected automated queries. Please try again later or use a different API key.'
                    else:
                        error_message = f'Google Drive API error: {str(e)}'
            else:
                error_details = json.loads(e.content.decode())
                error_message = error_details.get('error', {}).get('message', str(e))
            
            if 'file not found' in error_message.lower():
                return jsonify({
                    'success': False,
                    'error': 'Folder not found. Make sure the folder is shared with "Anyone with the link can view".'
                })
            elif 'access denied' in error_message.lower():
                return jsonify({
                    'success': False,
                    'error': 'Access denied. Check your API key permissions and folder sharing settings.'
                })
            else:
                return jsonify({
                    'success': False,
                    'error': error_message
                })
                
    except Exception as e:
        logger.error(f"Error importing Google Drive folder: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        })

@app.route('/api/tokens/<token_id>', methods=['PUT'])
@login_required
def update_token(token_id):
    """Update token information"""
    try:
        token_path = os.path.join(TOKENS_FOLDER, f"{token_id}.json")
        if not os.path.exists(token_path):
            return jsonify({'success': False, 'error': 'Token not found'})
        
        # Get update data
        data = request.get_json()
        account_name = data.get('account', '').strip()
        
        if not account_name:
            return jsonify({'success': False, 'error': 'Account name is required'})
        
        # Load token data
        with open(token_path, 'r', encoding='utf-8') as f:
            token_data = json.load(f)
        
        # Update account name
        token_data['account'] = account_name
        
        # Save updated token data
        with open(token_path, 'w', encoding='utf-8') as f:
            json.dump(token_data, f, indent=2, ensure_ascii=False)
        
        # Update in-memory cache if exists
        if token_id in youtube_tokens:
            youtube_tokens[token_id]['data'] = token_data
            youtube_tokens[token_id]['account'] = account_name
        
        add_log_message(f'Token account name updated: {account_name}')
        
        return jsonify({
            'success': True,
            'message': 'Token account name updated successfully'
        })
        
    except Exception as e:
        logger.error(f"Error updating token: {e}")
        return jsonify({'success': False, 'error': str(e)})


# PERBAIKAN: Debug routes untuk troubleshooting
@app.route('/api/streams/<stream_id>/debug', methods=['GET'])
@login_required
def debug_stream_status(stream_id):
    """Debug stream status untuk troubleshooting"""
    try:
        if stream_id not in stream_configs:
            return jsonify({'success': False, 'error': 'Stream not found'})
        
        config = stream_configs[stream_id]
        
        debug_info = {
            'stream_id': stream_id,
            'config': {
                'name': config.get('name'),
                'active': config.get('active', False),
                'video_duration': config.get('video_duration', 0),
                'repeat_all': config.get('repeat_all', False),
                'encoding_mode': config.get('encoding_mode'),
                'playlist_count': len(config.get('playlist', [])),
                'current_video': config.get('current_video'),
                'elapsed': config.get('elapsed', 0),
                'progress': config.get('progress', 0)
            },
            'runtime_status': {
                'stop_flag': stop_flags.get(stream_id, False),
                'in_active_streams': stream_id in active_streams,
                'in_status_threads': stream_id in status_threads,
                'in_live_video_ids': stream_id in live_video_ids
            }
        }
        
        # Get process info if active
        if stream_id in active_streams:
            stream = active_streams[stream_id]
            process = stream.get('process')
            if process:
                debug_info['process'] = {
                    'pid': process.pid,
                    'poll': process.poll(),
                    'is_running': process.poll() is None,
                    'start_time': stream.get('start_time', '').isoformat() if hasattr(stream.get('start_time', ''), 'isoformat') else str(stream.get('start_time', ''))
                }
        
        return jsonify({
            'success': True,
            'debug': debug_info
        })
        
    except Exception as e:
        logger.error(f"Error getting debug info: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/streams/<stream_id>/test-simple', methods=['POST'])
@login_required
def test_simple_stream(stream_id):
    """Test simple streaming tanpa YouTube API"""
    try:
        if stream_id not in stream_configs:
            return jsonify({'success': False, 'error': 'Stream not found'})
        
        config = stream_configs[stream_id]
        
        if config.get('active', False):
            return jsonify({'success': False, 'error': 'Stream already active'})
        
        # Get first video
        playlist = config.get('playlist', [])
        if not playlist:
            return jsonify({'success': False, 'error': 'No videos in playlist'})
        
        first_video = playlist[0]
        video_path = os.path.join(VIDEO_FOLDER, first_video['video'])
        
        if not os.path.exists(video_path):
            return jsonify({'success': False, 'error': 'Video file not found'})
        
        # Simple RTMP URL tanpa YouTube API
        rtmp_url = f"rtmp://a.rtmp.youtube.com/live2/{config['stream_key']}"
        
        # Reset stop flag
        stop_flags[stream_id] = False
        
        # Test simple streaming
        add_log_message(f"🧪 Testing simple stream: {first_video['video']}")
        
        success = stream_single_video_simple(
            stream_id, first_video.get('title', first_video['video']), 
            video_path, rtmp_url, config, time.time(), 300  # 5 minutes test
        )
        
        if success:
            return jsonify({
                'success': True,
                'message': 'Simple test stream completed successfully'
            })
        else:
            return jsonify({
                'success': False,
                'error': 'Simple test stream failed'
            })
        
    except Exception as e:
        logger.error(f"Error in simple test: {e}")
        return jsonify({'success': False, 'error': str(e)})
# File serving routes
@app.route('/uploads/<path:filename>')
@login_required
def uploaded_file(filename):
    """Serve uploaded files"""
    try:
        if filename.startswith('videos/'):
            return send_from_directory(VIDEO_FOLDER, filename[7:])
        elif filename.startswith('thumbnails/'):
            return send_from_directory(THUMBNAIL_FOLDER, filename[11:])
        else:
            return jsonify({'success': False, 'error': 'Invalid file path'}), 404
    except Exception as e:
        logger.error(f"Error serving file: {e}")
        return jsonify({'success': False, 'error': str(e)}), 404

# Static file serving
@app.route('/uploads/videos/<filename>')
@login_required
def uploaded_video(filename):
    """Serve uploaded videos"""
    return send_from_directory(VIDEO_FOLDER, filename)

@app.route('/uploads/thumbnails/<filename>')
@login_required
def uploaded_thumbnail(filename):
    """Serve uploaded thumbnails"""
    return send_from_directory(THUMBNAIL_FOLDER, filename)

# Signal handler for graceful shutdown
def signal_handler(sig, frame):
    """Handle Ctrl+C gracefully"""
    global stop_flags
    add_log_message('Shutting down desktop-style streamer gracefully...')
    
    # Stop all streams
    for stream_id in list(stream_configs.keys()):
        stop_flags[stream_id] = True
        stop_stream(stream_id)
    
    sys.exit(0)

# Initialize app
if __name__ == '__main__':
    # Setup signal handler
    signal.signal(signal.SIGINT, signal_handler)
    
    # Create directories
    for folder in [UPLOAD_FOLDER, VIDEO_FOLDER, THUMBNAIL_FOLDER, LOGS_FOLDER, PLAYLISTS_FOLDER, TEMPLATES_FOLDER, TOKENS_FOLDER, CSV_FOLDER]:
        os.makedirs(folder, exist_ok=True)
    
    # Load existing stream configurations
    load_stream_configs()
    
    # Test FFmpeg
    ffmpeg_test = test_ffmpeg_installation()
    if not ffmpeg_test['success']:
        logger.error(f"FFmpeg test failed: {ffmpeg_test['error']}")
        logger.error("Please install FFmpeg and ensure it's in your PATH")
    else:
        logger.info(f"FFmpeg detected: {ffmpeg_test['version']}")
    
    # Load existing tokens
    if os.path.exists(TOKENS_FOLDER):
        for filename in os.listdir(TOKENS_FOLDER):
            if filename.endswith('.json'):
                token_path = os.path.join(TOKENS_FOLDER, filename)
                try:
                    with open(token_path, 'r', encoding='utf-8') as f:
                        token_data = json.load(f)
                    token_id = filename.replace('.json', '')
                    youtube_tokens[token_id] = {
                        'data': token_data,
                        'uploaded_at': datetime.fromtimestamp(os.path.getmtime(token_path)).isoformat(),
                        'file_path': token_path,
                        'client_id': token_data.get('client_id', '')[:20] + '...',
                        'account': token_data.get('account', 'Unknown'),
                        'scopes': token_data.get('scopes', []),
                    }
                    logger.info(f"Loaded token: {token_id}")
                except Exception as e:
                    logger.error(f"Error loading token {filename}: {e}")
    
    # Start the Flask app
    logger.info("===========================================")
    logger.info("YouTube Live Streamer v2.0 - Desktop-Style Integration")
    logger.info("===========================================")
    logger.info(f"🚀 Desktop-style loop: ENABLED")
    logger.info(f"⚡ Stable streaming: OPTIMIZED")
    logger.info(f"🔄 Infinite loop: SUPPORTED")
    logger.info(f"Starting server on http://0.0.0.0:5000")
    logger.info("Press Ctrl+C to stop the server")
    logger.info("===========================================")
    
    app.run(host='0.0.0.0', port=5000, debug=True, threaded=True)