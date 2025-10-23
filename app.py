from flask import Flask, request, jsonify, send_from_directory, session, send_file
from flask_cors import CORS
from flask_session import Session
import pandas as pd
import os
from datetime import datetime, timedelta
import json
import time
import urllib.parse
import re
import hashlib
from functools import wraps
import io
import threading
import webbrowser
import sqlite3
import atexit
from contextlib import contextmanager

app = Flask(__name__, static_folder='frontend', static_url_path='')

# Use environment variable for secret key, fallback for development
app.secret_key = os.environ.get('SECRET_KEY', 'recruitconnect-secret-key-2024-change-in-production')

app.config['SESSION_TYPE'] = 'filesystem'
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=24)
app.config['SESSION_COOKIE_SECURE'] = True  # Enable in production
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

# Initialize extensions
Session(app)
CORS(app, supports_credentials=True)

def hash_password(password):
    """Hash password using SHA-256"""
    return hashlib.sha256(password.encode()).hexdigest()

# Database setup
def init_db():
    conn = sqlite3.connect('recruitment.db')
    cursor = conn.cursor()
    
    # Create users table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            password TEXT NOT NULL,
            name TEXT NOT NULL,
            role TEXT NOT NULL
        )
    ''')
    
    # Create candidates table - FIXED: Added all missing columns
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            interview_time TEXT,
            company TEXT,
            notes TEXT DEFAULT '',
            status TEXT DEFAULT 'no_reply',
            message_status TEXT DEFAULT 'not_sent',
            added_date TEXT,
            file_source TEXT,
            last_updated TEXT
        )
    ''')
    
    # Create activities table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS activities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            action TEXT NOT NULL,
            details TEXT
        )
    ''')
    
    # Create uploaded_files table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS uploaded_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            upload_time TEXT NOT NULL,
            size INTEGER NOT NULL
        )
    ''')
    
    # Check and add missing columns to candidates table
    cursor.execute("PRAGMA table_info(candidates)")
    columns = [column[1] for column in cursor.fetchall()]
    print(f"Existing columns in candidates table: {columns}")
    
    # List of required columns and their SQL definitions
    required_columns = {
        'notes': 'TEXT DEFAULT ""',
        'added_date': 'TEXT',
        'file_source': 'TEXT', 
        'last_updated': 'TEXT'
    }
    
    # Add any missing columns
    for column_name, column_type in required_columns.items():
        if column_name not in columns:
            print(f"Adding missing '{column_name}' column to candidates table...")
            try:
                cursor.execute(f'ALTER TABLE candidates ADD COLUMN {column_name} {column_type}')
                print(f"Successfully added '{column_name}' column")
            except Exception as e:
                print(f"Error adding {column_name} column: {e}")
    
    conn.commit()
    
    # Insert default users with properly hashed passwords
    default_password = hash_password('password')
    print(f"Initializing database with default password hash: {default_password}")
    
    default_users = [
        ('admin', default_password, 'Administrator', 'admin'),
        ('user1', default_password, 'User One', 'user'),
        ('user2', default_password, 'User Two', 'user'),
        ('user3', default_password, 'User Three', 'user'),
        ('user4', default_password, 'User Four', 'user')
    ]
    
    for user in default_users:
        cursor.execute('''
            INSERT OR REPLACE INTO users (username, password, name, role)
            VALUES (?, ?, ?, ?)
        ''', user)
    
    # Verify the users were inserted
    cursor.execute('SELECT username, password, role FROM users')
    users = cursor.fetchall()
    
    print("Users in database after initialization:")
    for user in users:
        print(f"Username: {user[0]}, Password: {user[1]}, Role: {user[2]}")
    
    conn.commit()
    conn.close()
    print("Database initialized successfully!")

# Initialize database on startup
init_db()

@contextmanager
def get_db_connection():
    conn = sqlite3.connect('recruitment.db')
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()

# In-memory storage for session data (complementary to database)
user_automation_queues = {}
user_automation_state = {}
user_activity_logs = {}  # This will be used alongside database logging
user_uploaded_files = {}  # Store uploaded Excel file info
whatsapp_sessions = {}   # Store WhatsApp session data

# Enhanced templates with modern placeholder format
DEFAULT_TEMPLATES = [
    {
        'id': 1,
        'name': 'Standard Interview Reminder',
        'content': 'Hello [name], Good [greeting]. Today you have an interview at [interview_time] for [company]. Please confirm whether you are available.'
    },
    {
        'id': 2,
        'name': 'Follow-up Reminder',
        'content': 'Hi [name], This is a reminder about your interview today at [interview_time] for [company]. Please be prepared and join on time.'
    },
    {
        'id': 3,
        'name': 'Reschedule Request',
        'content': 'Hello [name], We noticed you might need to reschedule your interview for [company]. Please let us know your availability for alternative times.'
    },
    {
        'id': 4,
        'name': 'Interview Confirmation',
        'content': 'Hi [name], Please confirm your availability for the interview today at [interview_time] for [company]. Reply with YES or NO.'
    },
    {
        'id': 5,
        'name': 'Thank You Message',
        'content': 'Hello [name], Thank you for attending the interview for [company]. We will get back to you with updates soon.'
    },
    {
        'id': 6,
        'name': 'Quick Check-in',
        'content': 'Hi [name], Quick check: Are you available for the interview at [interview_time] for [company]?'
    },
    {
        'id': 7,
        'name': 'Urgent Follow-up',
        'content': 'Hello [name], URGENT: Your interview for [company] is scheduled for [interview_time]. Please confirm immediately.'
    }
]

class PhoneValidator:
    def validate_phone(self, phone):
        """Validate Indian phone number"""
        if not phone or not isinstance(phone, str):
            return False
        
        clean_phone = phone.strip()
        clean_phone = re.sub(r'[\s\-\(\)]', '', clean_phone)
        
        patterns = [
            r'^\+91[6-9]\d{9}$',
            r'^91[6-9]\d{9}$',
            r'^[6-9]\d{9}$'
        ]
        
        for pattern in patterns:
            if re.match(pattern, clean_phone):
                return True
        
        return False

    def format_phone(self, phone):
        """Format phone number to standard format"""
        clean_phone = phone.strip()
        clean_phone = re.sub(r'[\s\-\(\)]', '', clean_phone)
        
        if re.match(r'^[6-9]\d{9}$', clean_phone):
            return f"+91{clean_phone}"
        elif re.match(r'^91[6-9]\d{9}$', clean_phone):
            return f"+{clean_phone}"
        elif re.match(r'^\+91[6-9]\d{9}$', clean_phone):
            return clean_phone
        
        return phone

phone_validator = PhoneValidator()

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return jsonify({'success': False, 'error': 'Authentication required'}), 401
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return jsonify({'success': False, 'error': 'Authentication required'}), 401
        
        # Check if user is admin from database
        user_id = session.get('user_id')
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT role FROM users WHERE username = ?', (user_id,))
            user = cursor.fetchone()
            
            if not user or user['role'] != 'admin':
                return jsonify({'success': False, 'error': 'Admin access required'}), 403
        
        return f(*args, **kwargs)
    return decorated_function

def get_user_data():
    """Get current user's data"""
    user_id = session.get('user_id')
    if not user_id:
        return None
    
    # Initialize user-specific in-memory states
    if user_id not in user_automation_queues:
        user_automation_queues[user_id] = []
        user_automation_state[user_id] = {
            'current_index': 0,
            'is_running': False,
            'is_paused': False,
            'current_message': None
        }
        user_activity_logs[user_id] = []
        user_uploaded_files[user_id] = []
        whatsapp_sessions[user_id] = {
            'is_active': False,
            'last_activity': None,
            'session_started': None
        }
    
    return user_id

def log_activity(user_id, action, details):
    """Log user activity to database"""
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO activities (user_id, timestamp, action, details)
                VALUES (?, ?, ?, ?)
            ''', (user_id, datetime.now().isoformat(), action, json.dumps(details)))
            conn.commit()
    except Exception as e:
        print(f"Error logging activity: {e}")

def group_candidates_by_time(candidates):
    """Group candidates by interview time"""
    groups = {}
    for candidate in candidates:
        time_str = candidate.get('interview_time', 'Not Specified')
        if time_str in ['Not Specified', 'Not specified', '']:
            group_key = 'Not Specified'
        else:
            # Extract time part and create group key
            time_match = re.search(r'(\d{1,2}):?(\d{2})?\s*(AM|PM|am|pm)?', time_str, re.IGNORECASE)
            if time_match:
                hour = int(time_match.group(1))
                period = time_match.group(3).upper() if time_match.group(3) else ''
                if period == 'PM' and hour < 12:
                    hour += 12
                elif period == 'AM' and hour == 12:
                    hour = 0
                display_hour = hour % 12 or 12
                display_period = 'AM' if hour < 12 else 'PM'
                group_key = f"{display_hour} {display_period}"
            else:
                group_key = 'Other Times'

        if group_key not in groups:
            groups[group_key] = []
        groups[group_key].append(candidate)
    
    return groups

# Serve frontend files
@app.route('/')
def serve_frontend():
    return send_from_directory('frontend', 'index.html')

@app.route('/<path:path>')
def serve_static_files(path):
    return send_from_directory('frontend', path)

# Authentication routes
@app.route('/api/login', methods=['POST'])
def login():
    try:
        data = request.get_json()
        username = data.get('username')
        password = data.get('password')

        if not username or not password:
            return jsonify({'success': False, 'error': 'Username and password required'}), 400

        # Check credentials against database
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM users WHERE username = ?', (username,))
            user = cursor.fetchone()

            if not user:
                print(f"Login failed: User '{username}' not found")
                return jsonify({'success': False, 'error': 'Invalid credentials'}), 401

            # Debug: Print what we're comparing
            input_hash = hash_password(password)
            print(f"Login attempt: {username}")
            print(f"Input hash: {input_hash}")
            print(f"Stored hash: {user['password']}")
            print(f"Match: {user['password'] == input_hash}")

            if user['password'] != input_hash:
                print(f"Login failed: Password mismatch for user '{username}'")
                return jsonify({'success': False, 'error': 'Invalid credentials'}), 401

            # Create session
            session.permanent = True
            session['user_id'] = username
            session['user_name'] = user['name']
            session['user_role'] = user['role']

            log_activity(username, 'login', {'ip': request.remote_addr})

            print(f"Login successful: {username} (Role: {user['role']})")
            return jsonify({
                'success': True,
                'message': 'Login successful',
                'user': {
                    'id': username,
                    'name': user['name'],
                    'role': user['role']
                }
            })

    except Exception as e:
        print(f"Login error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/logout', methods=['POST'])
@login_required
def logout():
    user_id = session.get('user_id')
    log_activity(user_id, 'logout', {})
    session.clear()
    return jsonify({'success': True, 'message': 'Logout successful'})

@app.route('/api/user')
@login_required
def get_user():
    return jsonify({
        'success': True,
        'user': {
            'id': session['user_id'],
            'name': session['user_name'],
            'role': session['user_role']
        }
    })

# Admin routes
@app.route('/api/admin/users')
@admin_required
def get_all_users():
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT username, name, role FROM users')
            users_data = cursor.fetchall()
            
            users = []
            for user in users_data:
                # Get candidate count for each user
                cursor.execute('SELECT COUNT(*) as count FROM candidates WHERE user_id = ?', (user['username'],))
                candidate_count = cursor.fetchone()['count']
                
                # Get last activity
                cursor.execute('''
                    SELECT timestamp FROM activities 
                    WHERE user_id = ? 
                    ORDER BY timestamp DESC 
                    LIMIT 1
                ''', (user['username'],))
                last_activity = cursor.fetchone()
                
                users.append({
                    'id': user['username'],
                    'name': user['name'],
                    'role': user['role'],
                    'candidate_count': candidate_count,
                    'last_activity': last_activity['timestamp'] if last_activity else None
                })
            
            return jsonify({'success': True, 'users': users})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/admin/activities')
@admin_required
def get_all_activities():
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT a.*, u.name as user_name 
                FROM activities a 
                JOIN users u ON a.user_id = u.username 
                ORDER BY a.timestamp DESC 
                LIMIT 100
            ''')
            activities = cursor.fetchall()
            
            all_activities = []
            for activity in activities:
                all_activities.append({
                    'user_id': activity['user_id'],
                    'user_name': activity['user_name'],
                    'timestamp': activity['timestamp'],
                    'action': activity['action'],
                    'details': json.loads(activity['details']) if activity['details'] else {}
                })
            
            return jsonify({'success': True, 'activities': all_activities})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/admin/user-data/<user_id>')
@admin_required
def get_user_data_admin(user_id):
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            
            # Get user info
            cursor.execute('SELECT username, name, role FROM users WHERE username = ?', (user_id,))
            user = cursor.fetchone()
            
            if not user:
                return jsonify({'success': False, 'error': 'User not found'}), 404

            # Get candidates
            cursor.execute('SELECT * FROM candidates WHERE user_id = ?', (user_id,))
            candidates_data = cursor.fetchall()
            candidates = [dict(candidate) for candidate in candidates_data]

            # Get activities
            cursor.execute('SELECT * FROM activities WHERE user_id = ? ORDER BY timestamp DESC LIMIT 50', (user_id,))
            activities_data = cursor.fetchall()
            activities = [dict(activity) for activity in activities_data]

            # Calculate stats
            available_count = len([c for c in candidates if c.get('status') == 'available'])
            not_available_count = len([c for c in candidates if c.get('status') == 'not_available'])
            message_sent_count = len([c for c in candidates if c.get('message_status') == 'message_sent'])

            return jsonify({
                'success': True,
                'user': {
                    'id': user['username'],
                    'name': user['name'],
                    'role': user['role']
                },
                'candidates': candidates,
                'activities': activities,
                'stats': {
                    'total_candidates': len(candidates),
                    'available': available_count,
                    'not_available': not_available_count,
                    'message_sent': message_sent_count,
                    'automation_running': user_automation_state.get(user_id, {}).get('is_running', False)
                }
            })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# API routes
@app.route('/api/health')
def health_check():
    return jsonify({"status": "healthy", "timestamp": datetime.now().isoformat()})

@app.route('/api/templates')
@login_required
def get_templates():
    return jsonify({'templates': DEFAULT_TEMPLATES})

@app.route('/api/upload-excel', methods=['POST'])
@login_required
def upload_excel():
    try:
        user_id = get_user_data()
        if 'file' not in request.files:
            return jsonify({'error': 'No file uploaded'}), 400

        file = request.files['file']
        if file.filename == '':
            return jsonify({'error': 'No file selected'}), 400

        if not file.filename.endswith(('.xlsx', '.xls')):
            return jsonify({'error': 'Only Excel files are allowed'}), 400

        # Read and parse Excel file
        df = pd.read_excel(file)
        candidates = []

        # Map column names
        column_mapping = {}
        for col in df.columns:
            col_lower = str(col).lower()
            if 'name' in col_lower:
                column_mapping['name'] = col
            elif 'phone' in col_lower or 'mobile' in col_lower or 'contact' in col_lower:
                column_mapping['phone'] = col
            elif 'time' in col_lower or 'interview' in col_lower or 'schedule' in col_lower:
                column_mapping['interview_time'] = col
            elif 'company' in col_lower or 'organization' in col_lower:
                column_mapping['company'] = col

        current_time = datetime.now().isoformat()
        
        for index, row in df.iterrows():
            if pd.isna(row.iloc[0]):
                continue

            name = str(row[column_mapping.get('name', df.columns[0])]) if column_mapping.get('name') else f"Candidate {index+1}"
            phone = str(row[column_mapping.get('phone', df.columns[1])]) if column_mapping.get('phone') else ""
            interview_time = str(row[column_mapping.get('interview_time', df.columns[2])]) if column_mapping.get('interview_time') else "Not specified"
            company = str(row[column_mapping.get('company', df.columns[3])]) if column_mapping.get('company') else "Not specified"

            # Validate and format phone
            message_status = 'not_valid'
            if phone_validator.validate_phone(phone):
                formatted_phone = phone_validator.format_phone(phone)
                message_status = 'not_sent'

            candidate = {
                'name': name,
                'phone': formatted_phone if phone_validator.validate_phone(phone) else phone,
                'interview_time': interview_time,
                'company': company,
                'notes': '',  # Empty notes by default
                'status': 'no_reply',
                'message_status': message_status,
                'added_date': current_time,  # Use consistent timestamp
                'file_source': file.filename,
                'last_updated': current_time
            }
            candidates.append(candidate)

        # Store uploaded file info
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO uploaded_files (user_id, filename, upload_time, size)
                VALUES (?, ?, ?, ?)
            ''', (user_id, file.filename, current_time, len(file.read())))
            conn.commit()

        # Merge or replace data
        merge_data = request.form.get('merge', 'false').lower() == 'true'

        with get_db_connection() as conn:
            cursor = conn.cursor()
            
            if not merge_data:
                # Clear existing candidates for this user
                cursor.execute('DELETE FROM candidates WHERE user_id = ?', (user_id,))

            # Add new candidates with ALL columns
            for candidate in candidates:
                cursor.execute('''
                    INSERT INTO candidates 
                    (user_id, name, phone, interview_time, company, notes, status, message_status, added_date, file_source, last_updated)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    user_id, candidate['name'], candidate['phone'], candidate['interview_time'],
                    candidate['company'], candidate['notes'], candidate['status'],
                    candidate['message_status'], candidate['added_date'], candidate['file_source'], candidate['last_updated']
                ))

            conn.commit()

            # Get the final count
            cursor.execute('SELECT COUNT(*) as count FROM candidates WHERE user_id = ?', (user_id,))
            total_count = cursor.fetchone()['count']

        log_activity(user_id, 'file_upload', {
            'file_name': file.filename,
            'candidates_loaded': len(candidates),
            'merge': merge_data
        })

        return jsonify({
            'success': True,
            'message': f'Successfully loaded {len(candidates)} candidates',
            'candidates': candidates,
            'total_count': total_count,
            'file_name': file.filename
        })

    except Exception as e:
        print(f"Upload error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/uploaded-files')
@login_required
def get_uploaded_files():
    try:
        user_id = get_user_data()
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT filename, upload_time, size 
                FROM uploaded_files 
                WHERE user_id = ? 
                ORDER BY upload_time DESC
            ''', (user_id,))
            files = cursor.fetchall()
            
            file_info = [dict(file) for file in files]
            return jsonify({'success': True, 'files': file_info})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/add-candidates', methods=['POST'])
@login_required
def add_candidates():
    try:
        user_id = get_user_data()
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data received'}), 400

        candidates_list = data.get('candidates', [])
        valid_candidates = []

        for candidate_data in candidates_list:
            name = candidate_data.get('name', '').strip()
            phone = candidate_data.get('phone', '').strip()
            interview_time = candidate_data.get('interview_time', '').strip()
            company = candidate_data.get('company', '').strip()
            notes = candidate_data.get('notes', '').strip()  # Notes can be added manually

            if not name or not phone:
                continue

            message_status = 'not_valid'
            if phone_validator.validate_phone(phone):
                formatted_phone = phone_validator.format_phone(phone)
                message_status = 'not_sent'

            candidate = {
                'name': name,
                'phone': formatted_phone if phone_validator.validate_phone(phone) else phone,
                'interview_time': interview_time or 'Not specified',
                'company': company or 'Not specified',
                'notes': notes,  # Notes from manual entry
                'status': 'no_reply',
                'message_status': message_status,
                'added_date': datetime.now().isoformat(),
                'file_source': 'Manual Entry'
            }
            valid_candidates.append(candidate)

        # Add to database
        with get_db_connection() as conn:
            cursor = conn.cursor()
            for candidate in valid_candidates:
                cursor.execute('''
                    INSERT INTO candidates (user_id, name, phone, interview_time, company, notes, status, message_status, added_date, file_source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    user_id, candidate['name'], candidate['phone'], candidate['interview_time'],
                    candidate['company'], candidate['notes'], candidate['status'],
                    candidate['message_status'], candidate['added_date'], candidate['file_source']
                ))
            conn.commit()

        log_activity(user_id, 'manual_add_candidates', {'candidates_added': len(valid_candidates)})

        return jsonify({
            'success': True,
            'message': f'Added {len(valid_candidates)} candidates',
            'candidates': valid_candidates
        })

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/candidates', methods=['GET'])
@login_required
def get_candidates():
    try:
        user_id = get_user_data()
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM candidates WHERE user_id = ?', (user_id,))
            candidates_data = cursor.fetchall()
            
            candidates = [dict(candidate) for candidate in candidates_data]
            grouped_candidates = group_candidates_by_time(candidates)
            
            return jsonify({
                'success': True,
                'candidates': candidates,
                'grouped_candidates': grouped_candidates,
                'total_count': len(candidates)
            })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/delete-candidates', methods=['POST'])
@login_required
def delete_candidates():
    try:
        user_id = get_user_data()
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data received'}), 400

        candidate_ids = data.get('candidate_ids', [])
        if not candidate_ids:
            return jsonify({'success': False, 'error': 'No candidate IDs provided'}), 400

        with get_db_connection() as conn:
            cursor = conn.cursor()
            # Convert IDs to integers and create placeholders
            placeholders = ','.join('?' * len(candidate_ids))
            cursor.execute(f'DELETE FROM candidates WHERE id IN ({placeholders}) AND user_id = ?', 
                         [*candidate_ids, user_id])
            deleted_count = cursor.rowcount
            conn.commit()

        log_activity(user_id, 'delete_candidates', {
            'candidates_deleted': deleted_count,
            'candidate_ids': candidate_ids
        })

        return jsonify({
            'success': True,
            'message': f'Deleted {deleted_count} candidates'
        })

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/update-status', methods=['POST'])
@login_required
def update_status():
    try:
        user_id = get_user_data()
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data received'}), 400

        candidate_id = data.get('candidate_id')
        new_status = data.get('status')

        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE candidates 
                SET status = ?, last_updated = ?
                WHERE id = ? AND user_id = ?
            ''', (new_status, datetime.now().isoformat(), candidate_id, user_id))
            conn.commit()

        log_activity(user_id, 'update_status', {
            'candidate_id': candidate_id,
            'new_status': new_status
        })

        return jsonify({'success': True, 'message': 'Status updated successfully'})

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/update-message-status', methods=['POST'])
@login_required
def update_message_status():
    try:
        user_id = get_user_data()
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data received'}), 400

        candidate_id = data.get('candidate_id')
        new_status = data.get('status')

        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE candidates 
                SET message_status = ?, last_updated = ?
                WHERE id = ? AND user_id = ?
            ''', (new_status, datetime.now().isoformat(), candidate_id, user_id))
            conn.commit()

        return jsonify({'success': True, 'message': 'Message status updated successfully'})

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/update-candidate', methods=['POST'])
@login_required
def update_candidate():
    try:
        user_id = get_user_data()
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data received'}), 400

        candidate_id = data.get('id')
        updates = data.get('updates', {})

        with get_db_connection() as conn:
            cursor = conn.cursor()
            set_clause = ', '.join([f"{key} = ?" for key in updates.keys()])
            values = list(updates.values())
            values.extend([candidate_id, user_id])
            
            cursor.execute(f'''
                UPDATE candidates 
                SET {set_clause}, last_updated = ?
                WHERE id = ? AND user_id = ?
            ''', [*updates.values(), datetime.now().isoformat(), candidate_id, user_id])
            conn.commit()

        log_activity(user_id, 'update_candidate', {
            'candidate_id': candidate_id,
            'updates': updates
        })

        return jsonify({'success': True, 'message': 'Candidate updated successfully'})

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/update-notes', methods=['POST'])
@login_required
def update_notes():
    try:
        user_id = get_user_data()
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data received'}), 400

        candidate_id = data.get('candidate_id')
        notes = data.get('notes', '')

        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE candidates 
                SET notes = ?, last_updated = ?
                WHERE id = ? AND user_id = ?
            ''', (notes, datetime.now().isoformat(), candidate_id, user_id))
            conn.commit()

        log_activity(user_id, 'update_notes', {'candidate_id': candidate_id})

        return jsonify({'success': True, 'message': 'Notes updated successfully'})

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/send-messages', methods=['POST'])
@login_required
def send_messages():
    try:
        user_id = get_user_data()
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data received'}), 400

        template_id = data.get('template_id')
        custom_message = data.get('custom_message')
        candidate_ids = data.get('candidate_ids', [])
        send_method = data.get('send_method', 'web')

        # Get appropriate greeting
        current_hour = datetime.now().hour
        if current_hour < 12:
            greeting = "Morning"
        elif current_hour < 17:
            greeting = "Afternoon"
        else:
            greeting = "Evening"

        # Get candidates from database
        with get_db_connection() as conn:
            cursor = conn.cursor()
            if not candidate_ids:
                cursor.execute('SELECT * FROM candidates WHERE user_id = ?', (user_id,))
            else:
                placeholders = ','.join('?' * len(candidate_ids))
                cursor.execute(f'SELECT * FROM candidates WHERE id IN ({placeholders}) AND user_id = ?', 
                             [*candidate_ids, user_id])
            
            candidates_to_message = [dict(row) for row in cursor.fetchall()]

        # Generate WhatsApp URLs
        whatsapp_urls = []
        for candidate in candidates_to_message:
            if template_id:
                template = next((t for t in DEFAULT_TEMPLATES if t['id'] == template_id), None)
                if template:
                    message = template['content'].replace('[name]', candidate['name'])\
                                                .replace('[greeting]', greeting)\
                                                .replace('[interview_time]', candidate['interview_time'])\
                                                .replace('[company]', candidate['company'])
                else:
                    message = "Template not found"
            else:
                message = custom_message.replace('[name]', candidate['name'])\
                                       .replace('[interview_time]', candidate['interview_time'])\
                                       .replace('[company]', candidate['company'])\
                                       .replace('[greeting]', greeting)

            clean_phone = candidate['phone'].replace('+', '').replace(' ', '').replace('-', '')
            encoded_message = urllib.parse.quote(message)

            if send_method == 'app':
                whatsapp_url = f"whatsapp://send?phone={clean_phone}&text={encoded_message}"
            elif send_method == 'api':
                whatsapp_url = f"https://api.whatsapp.com/send?phone={clean_phone}&text={encoded_message}"
            else:
                whatsapp_url = f"https://web.whatsapp.com/send?phone={clean_phone}&text={encoded_message}&app_absent=1"

            whatsapp_urls.append({
                'candidate_id': candidate['id'],
                'name': candidate['name'],
                'phone': candidate['phone'],
                'url': whatsapp_url,
                'message': message,
                'type': send_method
            })

        log_activity(user_id, 'send_messages', {
            'template_id': template_id,
            'custom_message': custom_message is not None,
            'candidates_count': len(whatsapp_urls),
            'send_method': send_method
        })

        return jsonify({
            'success': True,
            'message': f'Generated {len(whatsapp_urls)} WhatsApp URLs',
            'urls': whatsapp_urls,
            'total_count': len(whatsapp_urls)
        })

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/start-automation', methods=['POST'])
@login_required
def start_automation():
    try:
        user_id = get_user_data()
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data received'}), 400

        template_id = data.get('template_id')
        custom_message = data.get('custom_message')
        candidate_ids = data.get('candidate_ids', [])
        send_method = data.get('send_method', 'web')

        # Clear previous queue and reset index
        user_automation_queues[user_id].clear()
        user_automation_state[user_id] = {
            'current_index': 0,
            'is_running': True,
            'is_paused': False,
            'current_message': None
        }

        # Get appropriate greeting
        current_hour = datetime.now().hour
        if current_hour < 12:
            greeting = "Morning"
        elif current_hour < 17:
            greeting = "Afternoon"
        else:
            greeting = "Evening"

        # Get candidates from database
        with get_db_connection() as conn:
            cursor = conn.cursor()
            if not candidate_ids:
                cursor.execute('SELECT * FROM candidates WHERE user_id = ?', (user_id,))
            else:
                placeholders = ','.join('?' * len(candidate_ids))
                cursor.execute(f'SELECT * FROM candidates WHERE id IN ({placeholders}) AND user_id = ?', 
                             [*candidate_ids, user_id])
            
            candidates_to_message = [dict(row) for row in cursor.fetchall()]

        if not candidates_to_message:
            return jsonify({'success': False, 'error': 'No candidates available for messaging'}), 400

        # Generate WhatsApp URLs with proper encoding
        for candidate in candidates_to_message:
            if template_id:
                template = next((t for t in DEFAULT_TEMPLATES if t['id'] == template_id), None)
                if template:
                    message = template['content'].replace('[name]', candidate['name'])\
                                                .replace('[greeting]', greeting)\
                                                .replace('[interview_time]', candidate['interview_time'])\
                                                .replace('[company]', candidate['company'])
                else:
                    message = "Template not found"
            else:
                message = custom_message.replace('[name]', candidate['name'])\
                                       .replace('[interview_time]', candidate['interview_time'])\
                                       .replace('[company]', candidate['company'])\
                                       .replace('[greeting]', greeting)

            clean_phone = candidate['phone'].replace('+', '').replace(' ', '').replace('-', '')
            encoded_message = urllib.parse.quote(message)

            if send_method == 'app':
                whatsapp_url = f"whatsapp://send?phone={clean_phone}&text={encoded_message}"
            elif send_method == 'api':
                whatsapp_url = f"https://api.whatsapp.com/send?phone={clean_phone}&text={encoded_message}"
            else:
                whatsapp_url = f"https://web.whatsapp.com/send?phone={clean_phone}&text={encoded_message}&app_absent=1"

            user_automation_queues[user_id].append({
                'candidate_id': candidate['id'],
                'name': candidate['name'],
                'phone': candidate['phone'],
                'url': whatsapp_url,
                'message': message,
                'type': send_method
            })

        log_activity(user_id, 'start_automation', {
            'template_id': template_id,
            'custom_message': custom_message is not None,
            'queue_length': len(user_automation_queues[user_id]),
            'send_method': send_method
        })

        return jsonify({
            'success': True,
            'message': f'Started automation with {len(user_automation_queues[user_id])} messages',
            'queue_length': len(user_automation_queues[user_id]),
            'current_index': user_automation_state[user_id]['current_index']
        })

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/get-next-message', methods=['GET'])
@login_required
def get_next_message():
    try:
        user_id = get_user_data()
        state = user_automation_state[user_id]
        queue = user_automation_queues[user_id]

        if not queue:
            return jsonify({'success': False, 'error': 'No messages in queue'}), 404

        if state['current_index'] >= len(queue):
            return jsonify({'success': False, 'error': 'No more messages in queue'}), 404

        next_message = queue[state['current_index']]
        # Store current message in state for reference
        state['current_message'] = next_message

        return jsonify({
            'success': True,
            'message': next_message,
            'current_index': state['current_index'],
            'remaining': len(queue) - state['current_index'] - 1,
            'total': len(queue)
        })

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/mark-sent', methods=['POST'])
@login_required
def mark_sent():
    try:
        user_id = get_user_data()
        state = user_automation_state[user_id]
        queue = user_automation_queues[user_id]

        if state['current_index'] < len(queue):
            sent_message = queue[state['current_index']]
            
            # Update database
            with get_db_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    UPDATE candidates 
                    SET message_status = 'message_sent', last_updated = ?
                    WHERE id = ? AND user_id = ?
                ''', (datetime.now().isoformat(), sent_message['candidate_id'], user_id))
                conn.commit()

            state['current_index'] += 1
            state['current_message'] = None

            log_activity(user_id, 'automation_message_sent', {
                'candidate_id': sent_message['candidate_id'],
                'candidate_name': sent_message['name'],
                'current_index': state['current_index'],
                'remaining': len(queue) - state['current_index']
            })

            return jsonify({
                'success': True,
                'message': 'Message marked as sent',
                'current_index': state['current_index'],
                'remaining': len(queue) - state['current_index'],
                'total': len(queue)
            })
        else:
            return jsonify({'success': False, 'error': 'No messages in queue'}), 404

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/mark-not-sent', methods=['POST'])
@login_required
def mark_not_sent():
    try:
        user_id = get_user_data()
        state = user_automation_state[user_id]
        queue = user_automation_queues[user_id]

        if state['current_index'] < len(queue):
            sent_message = queue[state['current_index']]
            
            with get_db_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    UPDATE candidates 
                    SET message_status = 'not_sent', last_updated = ?
                    WHERE id = ? AND user_id = ?
                ''', (datetime.now().isoformat(), sent_message['candidate_id'], user_id))
                conn.commit()

            state['current_index'] += 1
            state['current_message'] = None

            return jsonify({
                'success': True,
                'message': 'Message marked as not sent',
                'current_index': state['current_index'],
                'remaining': len(queue) - state['current_index'],
                'total': len(queue)
            })
        else:
            return jsonify({'success': False, 'error': 'No messages in queue'}), 404

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/mark-skipped', methods=['POST'])
@login_required
def mark_skipped():
    try:
        user_id = get_user_data()
        state = user_automation_state[user_id]
        queue = user_automation_queues[user_id]

        if state['current_index'] < len(queue):
            sent_message = queue[state['current_index']]
            
            with get_db_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    UPDATE candidates 
                    SET message_status = 'skipped', last_updated = ?
                    WHERE id = ? AND user_id = ?
                ''', (datetime.now().isoformat(), sent_message['candidate_id'], user_id))
                conn.commit()

            state['current_index'] += 1
            state['current_message'] = None

            return jsonify({
                'success': True,
                'message': 'Message marked as skipped',
                'current_index': state['current_index'],
                'remaining': len(queue) - state['current_index'],
                'total': len(queue)
            })
        else:
            return jsonify({'success': False, 'error': 'No messages in queue'}), 404

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/mark-whatsapp-not-available', methods=['POST'])
@login_required
def mark_whatsapp_not_available():
    try:
        user_id = get_user_data()
        state = user_automation_state[user_id]
        queue = user_automation_queues[user_id]

        if state['current_index'] < len(queue):
            sent_message = queue[state['current_index']]
            
            with get_db_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    UPDATE candidates 
                    SET message_status = 'whatsapp_not_available', last_updated = ?
                    WHERE id = ? AND user_id = ?
                ''', (datetime.now().isoformat(), sent_message['candidate_id'], user_id))
                conn.commit()

            state['current_index'] += 1
            state['current_message'] = None

            log_activity(user_id, 'automation_whatsapp_not_available', {
                'candidate_id': sent_message['candidate_id'],
                'candidate_name': sent_message['name']
            })

            return jsonify({
                'success': True,
                'message': 'Candidate marked as WhatsApp not available',
                'current_index': state['current_index'],
                'remaining': len(queue) - state['current_index'],
                'total': len(queue)
            })
        else:
            return jsonify({'success': False, 'error': 'No messages in queue'}), 404

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/pause-automation', methods=['POST'])
@login_required
def pause_automation():
    try:
        user_id = get_user_data()
        user_automation_state[user_id]['is_paused'] = True
        log_activity(user_id, 'pause_automation', {})
        return jsonify({'success': True, 'message': 'Automation paused'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/resume-automation', methods=['POST'])
@login_required
def resume_automation():
    try:
        user_id = get_user_data()
        user_automation_state[user_id]['is_paused'] = False
        log_activity(user_id, 'resume_automation', {})
        return jsonify({'success': True, 'message': 'Automation resumed'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/stop-automation', methods=['POST'])
@login_required
def stop_automation():
    try:
        user_id = get_user_data()
        user_automation_state[user_id] = {
            'current_index': 0,
            'is_running': False,
            'is_paused': False,
            'current_message': None
        }
        user_automation_queues[user_id].clear()
        log_activity(user_id, 'stop_automation', {})
        return jsonify({'success': True, 'message': 'Automation stopped successfully'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/get-automation-status', methods=['GET'])
@login_required
def get_automation_status():
    try:
        user_id = get_user_data()
        state = user_automation_state[user_id]
        queue = user_automation_queues[user_id]

        return jsonify({
            'success': True,
            'is_running': state['is_running'],
            'is_paused': state['is_paused'],
            'current_index': state['current_index'],
            'total_messages': len(queue),
            'remaining': len(queue) - state['current_index'],
            'current_message': state['current_message']
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/mark-all-pending', methods=['POST'])
@login_required
def mark_all_pending():
    try:
        user_id = get_user_data()
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE candidates 
                SET status = 'no_reply', last_updated = ?
                WHERE user_id = ?
            ''', (datetime.now().isoformat(), user_id))
            updated_count = cursor.rowcount
            conn.commit()

        log_activity(user_id, 'mark_all_pending', {'candidates_updated': updated_count})

        return jsonify({
            'success': True,
            'message': f'Marked all {updated_count} candidates as pending'
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/clear-data', methods=['POST'])
@login_required
def clear_data():
    try:
        user_id = get_user_data()
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT COUNT(*) as count FROM candidates WHERE user_id = ?', (user_id,))
            candidates_count = cursor.fetchone()['count']
            
            cursor.execute('DELETE FROM candidates WHERE user_id = ?', (user_id,))
            cursor.execute('DELETE FROM uploaded_files WHERE user_id = ?', (user_id,))
            conn.commit()

        user_automation_queues[user_id].clear()
        user_automation_state[user_id] = {
            'current_index': 0,
            'is_running': False,
            'is_paused': False,
            'current_message': None
        }

        log_activity(user_id, 'clear_all_data', {'candidates_cleared': candidates_count})

        return jsonify({
            'success': True,
            'message': 'All data cleared successfully',
            'total_count': 0
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/download-data', methods=['GET'])
@login_required
def download_data():
    try:
        user_id = get_user_data()
        
        # Create DataFrame from database - INCLUDES notes column in download
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM candidates WHERE user_id = ?', (user_id,))
            candidates_data = cursor.fetchall()
            
        data = []
        for candidate in candidates_data:
            data.append({
                'Name': candidate['name'],
                'Phone': candidate['phone'],
                'Interview Time': candidate['interview_time'],
                'Company': candidate['company'],
                'Notes': candidate.get('notes', ''),  # Include notes in download
                'Status': candidate['status'],
                'Message Status': candidate['message_status'],
                'Added Date': candidate['added_date'],
                'File Source': candidate.get('file_source', 'Manual Entry')
            })

        df = pd.DataFrame(data)

        # Create Excel file in memory
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, sheet_name='Candidates', index=False)
            
            # Auto-adjust column widths
            worksheet = writer.sheets['Candidates']
            for column in worksheet.columns:
                max_length = 0
                column_letter = column[0].column_letter
                for cell in column:
                    try:
                        if len(str(cell.value)) > max_length:
                            max_length = len(str(cell.value))
                    except:
                        pass
                adjusted_width = min(max_length + 2, 50)
                worksheet.column_dimensions[column_letter].width = adjusted_width
                
        output.seek(0)

        # Create filename with timestamp
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f'candidates_data_{timestamp}.xlsx'

        return send_file(
            output,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name=filename
        )

    except Exception as e:
        print(f"Download error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

# Enhanced WhatsApp Session Management
@app.route('/api/whatsapp/session-status', methods=['GET'])
@login_required
def get_whatsapp_session_status():
    user_id = get_user_data()
    session_data = whatsapp_sessions.get(user_id, {})
    return jsonify({
        'success': True,
        'is_active': session_data.get('is_active', False),
        'last_activity': session_data.get('last_activity'),
        'session_started': session_data.get('session_started')
    })

@app.route('/api/whatsapp/start-session', methods=['POST'])
@login_required
def start_whatsapp_session():
    try:
        user_id = get_user_data()
        # Update session status
        whatsapp_sessions[user_id] = {
            'is_active': True,
            'last_activity': datetime.now().isoformat(),
            'session_started': datetime.now().isoformat()
        }
        log_activity(user_id, 'whatsapp_session_started', {})
        return jsonify({
            'success': True,
            'message': 'WhatsApp session started successfully',
            'whatsapp_url': 'https://web.whatsapp.com',
            'instructions': 'Please complete QR code login in the new tab to start sending messages.'
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/whatsapp/stop-session', methods=['POST'])
@login_required
def stop_whatsapp_session():
    try:
        user_id = get_user_data()
        # Update session status
        whatsapp_sessions[user_id] = {
            'is_active': False,
            'last_activity': datetime.now().isoformat(),
            'session_started': None
        }
        log_activity(user_id, 'whatsapp_session_stopped', {})
        return jsonify({
            'success': True,
            'message': 'WhatsApp session stopped'
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/whatsapp/send-direct', methods=['POST'])
@login_required
def send_direct_message():
    try:
        user_id = get_user_data()
        data = request.get_json()
        phone = data.get('phone')
        message = data.get('message')

        if not phone or not message:
            return jsonify({'success': False, 'error': 'Phone and message are required'}), 400

        # Generate WhatsApp URL
        clean_phone = phone.replace('+', '').replace(' ', '').replace('-', '')
        encoded_message = urllib.parse.quote(message)
        whatsapp_url = f"https://web.whatsapp.com/send?phone={clean_phone}&text={encoded_message}&app_absent=1"

        log_activity(user_id, 'whatsapp_direct_message', {
            'phone': phone,
            'message_length': len(message)
        })

        return jsonify({
            'success': True,
            'message': 'WhatsApp URL generated successfully',
            'url': whatsapp_url,
            'phone': phone
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# Error handlers
@app.errorhandler(404)
def not_found(error):
    return jsonify({'success': False, 'error': 'Endpoint not found'}), 404

@app.errorhandler(405)
def method_not_allowed(error):
    return jsonify({'success': False, 'error': 'Method not allowed'}), 405

@app.errorhandler(500)
def internal_error(error):
    return jsonify({'success': False, 'error': 'Internal server error'}), 500

if __name__ == '__main__':
    # Create frontend directory if it doesn't exist
    if not os.path.exists('frontend'):
        os.makedirs('frontend')
    print("Created frontend directory")

    # Create assets directory for logo
    if not os.path.exists('frontend/assets'):
        os.makedirs('frontend/assets')
    print("Created assets directory")

    print("Starting RecruitConnect Server...")
    print("Access the application at: http://localhost:5000")
    print("Default users: admin/user1/user2/user3/user4 (password: password)")
    print("Admin user: admin (password: password)")
    
    # Use environment variable for port, default to 5000 for local development
    port = int(os.environ.get('PORT', 5000))
    # For production, use 0.0.0.0 to bind to all available interfaces
    app.run(host='0.0.0.0', port=port, debug=False)