import os
import time
from datetime import datetime
import io
import json
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from dotenv import load_dotenv
from werkzeug.utils import secure_filename
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

# Get absolute path to the directory containing app.py (crucial for Vercel)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Load environment variables (fails silently in Vercel, which is correct since environment variables are injected directly)
load_dotenv(os.path.join(BASE_DIR, '.env'))

app = Flask(__name__, static_folder=os.path.join(BASE_DIR, 'public'))
CORS(app)

PORT = int(os.getenv('PORT', 3000))
SPREADSHEET_ID = os.getenv('SPREADSHEET_ID')
DRIVE_FOLDER_ID = os.getenv('DRIVE_FOLDER_ID')

# Google API Credentials Setup
scopes = [
    'https://www.googleapis.com/auth/drive',
    'https://www.googleapis.com/auth/spreadsheets'
]
creds = None

# Method 1: Load from Vercel/Render Environment Variable (Safest for Public Repos)
env_creds = os.getenv('GOOGLE_CREDENTIALS')
if env_creds:
    try:
        creds_data = json.loads(env_creds)
        creds = service_account.Credentials.from_service_account_info(
            creds_data,
            scopes=scopes
        )
        print("Google API Credentials loaded successfully from GOOGLE_CREDENTIALS environment variable.")
    except Exception as e:
        print(f"Error loading credentials from GOOGLE_CREDENTIALS environment variable: {e}")

# Method 2: Fallback to local credentials.json file (For local dev or Private Repos)
if not creds:
    CREDENTIALS_FILE = os.path.join(BASE_DIR, 'credentials.json')
    if os.path.exists(CREDENTIALS_FILE):
        try:
            creds = service_account.Credentials.from_service_account_file(
                CREDENTIALS_FILE,
                scopes=scopes
            )
            print("Google API Credentials loaded successfully from credentials.json.")
        except Exception as e:
            print(f"Error loading credentials.json: {e}")
    else:
        print("WARNING: No Google API credentials found (neither GOOGLE_CREDENTIALS env var nor credentials.json file). Integrations will fail.")


def upload_to_drive(file_obj, applicant_name):
    """Uploads the file object to Google Drive folder and returns shareable webViewLink"""
    if not creds:
        raise Exception("Google credentials are not configured. Please add credentials.json.")
    
    if not DRIVE_FOLDER_ID:
        raise Exception("DRIVE_FOLDER_ID is not configured in the environment.")
        
    drive_service = build('drive', 'v3', credentials=creds)
    
    # Safe filename formatting
    file_ext = os.path.splitext(file_obj.filename)[1]
    safe_name = applicant_name.replace(' ', '_')
    filename = f"{safe_name}_CV_{int(time.time())}{file_ext}"
    
    print(f"Uploading {filename} to Google Drive folder {DRIVE_FOLDER_ID}...")
    
    # Read file to memory buffer (Vercel Serverless safe)
    file_data = file_obj.read()
    media_body = MediaIoBaseUpload(io.BytesIO(file_data), mimetype=file_obj.mimetype, resumable=True)
    
    file_metadata = {
        'name': filename,
        'parents': [DRIVE_FOLDER_ID]
    }
    
    # Create the file
    drive_file = drive_service.files().create(
        body=file_metadata,
        media_body=media_body,
        fields='id, webViewLink'
    ).execute()
    
    file_id = drive_file.get('id')
    web_link = drive_file.get('webViewLink')
    print(f"File uploaded successfully. ID: {file_id}")
    
    # Set public sharing permission
    print("Applying reader permissions for public links...")
    permission = {
        'type': 'anyone',
        'role': 'reader'
    }
    drive_service.permissions().create(
        fileId=file_id,
        body=permission
    ).execute()
    
    return web_link

def insert_and_sort_in_sheets(new_application):
    """Appends new application, sorts sheet, and writes back."""
    if not creds:
        raise Exception("Google credentials are not configured. Please add credentials.json.")
        
    if not SPREADSHEET_ID or "YOUR_GOOGLE_SPREADSHEET" in SPREADSHEET_ID:
        raise Exception("SPREADSHEET_ID is not configured in the environment.")
        
    sheets_service = build('sheets', 'v4', credentials=creds)
    sheet = sheets_service.spreadsheets()
    
    header_row = [
        'Timestamp',
        'Full Name',
        'Governorate',
        'Engineering Specialization',
        'Years of Experience',
        'Skills',
        'Expected Salary',
        'Portfolio Link',
        'CV Link'
    ]
    
    print("Reading current values from Google Sheet...")
    existing_rows = []
    try:
        result = sheet.values().get(spreadsheetId=SPREADSHEET_ID, range="A:I").execute()
        existing_rows = result.get('values', [])
    except Exception as e:
        print(f"Could not read sheet. A new one will be created. Error: {e}")
        
    header_exists = False
    applicant_rows = []
    
    if len(existing_rows) > 0:
        first_row = existing_rows[0]
        if first_row[0] == 'Timestamp' or first_row[1] == 'Full Name':
            header_exists = True
            applicant_rows = existing_rows[1:]
        else:
            applicant_rows = existing_rows
            
    # Add Cairo timestamp
    import pytz
    cairo_tz = pytz.timezone('Africa/Cairo')
    cairo_time = datetime.now(cairo_tz)
    timestamp_str = cairo_time.strftime("%m/%d/%Y, %I:%M:%S %p")
    
    new_row = [
        timestamp_str,
        new_application['name'],
        new_application['governorate'],
        new_application['specialization'],
        new_application['experience'],
        new_application['skills'],
        new_application['salary'],
        new_application['portfolio'],
        new_application['cv_link']
    ]
    
    applicant_rows.append(new_row)
    
    # Define priority dictionaries
    gov_priority = {
        'Dakahlia': 1,
        'Gharbia': 2,
        'Damietta': 3,
        'Sharkia': 3,
        'Other': 4
    }
    
    exp_priority = {
        '5+ Years': 1,
        '3-5 Years': 2,
        '1-3 Years': 3,
        'Fresh Graduate': 4
    }
    
    def sorting_key(row):
        gov = row[2] if len(row) > 2 else 'Other'
        exp = row[4] if len(row) > 4 else 'Fresh Graduate'
        ts_str = row[0] if len(row) > 0 else ''
        
        gov_val = gov_priority.get(gov, 4)
        exp_val = exp_priority.get(exp, 4)
        
        try:
            dt = datetime.strptime(ts_str, "%m/%d/%Y, %I:%M:%S %p")
            ts_val = dt.timestamp()
        except Exception:
            ts_val = 0
            
        return (gov_val, exp_val, -ts_val)
        
    print("Re-sorting applications...")
    applicant_rows.sort(key=sorting_key)
    
    # Final data block
    final_values = [header_row] + applicant_rows
    
    # Clear old data range
    print("Clearing spreadsheet columns A to I...")
    sheet.values().clear(spreadsheetId=SPREADSHEET_ID, range="A:I").execute()
    
    # Write sorted range
    print(f"Writing {len(final_values)} rows back to Google Sheets...")
    body = {
        'values': final_values
    }
    sheet.values().update(
        spreadsheetId=SPREADSHEET_ID,
        range=f"A1:I{len(final_values)}",
        valueInputOption="USER_ENTERED",
        body=body
    ).execute()
    
    print("Google Sheets updated and sorted successfully.")

# API Endpoint to receive job applications
@app.route('/api/apply', methods=['POST'])
def apply():
    try:
        # Get textual values
        name = request.form.get('name')
        governorate = request.form.get('governorate')
        specialization = request.form.get('specialization')
        experience = request.form.get('experience')
        skills = request.form.get('skills', 'None Specified')
        salary = request.form.get('salary', 'Not Specified')
        portfolio = request.form.get('portfolio')
        
        cv_file = request.files.get('cv')
        
        # Validation
        if not all([name, governorate, specialization, experience, portfolio, cv_file]):
            return jsonify({'success': False, 'error': 'Missing required fields.'}), 400
            
        file_ext = os.path.splitext(cv_file.filename)[1].lower()
        if file_ext not in ['.pdf', '.doc', '.docx']:
            return jsonify({'success': False, 'error': 'Only PDF, DOC, and DOCX files are allowed.'}), 400
            
        if not creds:
            return jsonify({'success': False, 'error': 'Google API credentials are not set up on the server.'}), 500
            
        # 1. Upload CV to Google Drive
        cv_link = upload_to_drive(cv_file, name)
        
        # 2. Package and insert application data
        application = {
            'name': name,
            'governorate': governorate,
            'specialization': specialization,
            'experience': experience,
            'skills': skills,
            'salary': salary,
            'portfolio': portfolio,
            'cv_link': cv_link
        }
        
        insert_and_sort_in_sheets(application)
        
        return jsonify({
            'success': True,
            'message': 'Your application has been submitted and registered successfully.',
            'cvLink': cv_link
        })
        
    except Exception as e:
        print(f"Error handling request: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

# Serve static frontend folder (Compatible with local running and Vercel routing fallback)
@app.route('/', defaults={'path': ''})
@app.route('/<path:path>')
def serve(path):
    if path != "" and os.path.exists(os.path.join(app.static_folder, path)):
        return send_from_directory(app.static_folder, path)
    else:
        return send_from_directory(app.static_folder, 'index.html')

if __name__ == '__main__':
    print(f"=======================================================")
    print(f" Esnadco Solutions Portal Running on http://localhost:{PORT}")
    print(f"=======================================================")
    app.run(host='0.0.0.0', port=PORT, debug=True)
