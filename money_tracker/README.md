# Money Tracker

A small Flask application for recording money sent to a group of recipients. It
stores data in SQLite and keeps each account's recipients and payments private
to that account.

## Requirements

- Python 3.15
- Flask
- Flask-WTF
- Pillow
- pandas
- matplotlib

Install the required packages from PowerShell:

```powershell
python -m pip install Flask Flask-WTF Pillow pandas matplotlib
```

## Run the application

Open PowerShell in this folder:

```powershell
Set-Location 'C:\Users\Lenovo\OneDrive\Desktop\Mine\money_tracker'
```

Create a strong secret once with Python:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Copy the printed value and set it as an environment variable in the terminal
before starting the app. Reuse the same value when you start the app again:

```powershell
$env:SECRET_KEY = 'paste-your-generated-secret-here'
python app.py
```

Open <http://127.0.0.1:5000> in your browser. Keep the terminal open while
using the application. Do not put the secret key in source code or share it.

The Flask routes and database logic are in
[`import sqlite3.py`](../import%20sqlite3.py). The `app.py` file in this folder
launches that application so the run command remains `python app.py`. HTML
templates are in `templates/`, and the responsive stylesheet is
`static/style.css`.

## Public hosting on PythonAnywhere

The local `python app.py` command is for development only. To make the site
available over the internet, create a PythonAnywhere web app and use its WSGI
configuration rather than running Flask's development server.

1. Upload `import sqlite3.py` and this `money_tracker` folder to your PythonAnywhere
   home directory. Do not upload `.venv` or the unrelated `site.db` at the
   workspace root. To keep existing app data, securely transfer
   `money_tracker/site.db`, `private_submissions/`, and
   `private_profile_pictures/` from this folder; chart images can be regenerated.
2. Create a virtual environment using a Python version supported by
   PythonAnywhere. Install dependencies with
   `pip install -r /home/YOUR_USERNAME/money_tracker/requirements.txt`.
3. Create `/home/YOUR_USERNAME/.env` using PythonAnywhere's file editor. Set a
   new `SECRET_KEY` there, and set `SESSION_COOKIE_SECURE=true`. If creating the
   first administrator, also set `ADMIN_USERNAME` and `ADMIN_PASSWORD`. Keep
   this file out of any public source repository.
4. In the PythonAnywhere Web tab, set the virtualenv and edit its WSGI file.
   Replace `YOUR_USERNAME` with your account name and use:

   ```python
   import sys
   from dotenv import load_dotenv

   project_root = "/home/YOUR_USERNAME"
   if project_root not in sys.path:
       sys.path.insert(0, project_root)

   load_dotenv("/home/YOUR_USERNAME/.env")

   from money_tracker.wsgi import application
   ```

5. Reload the web app. Use its HTTPS address to sign in, then verify the
   account, database, and private-file access before sharing the URL.

The WSGI entry point is `wsgi.py`; it initializes the database and exposes the
Flask application to PythonAnywhere. The database and private files must remain
in the account's persistent home directory. Rotate any secret key that has
already been exposed, and use a unique administrator password.

## Using the application

1. Register an account and sign in.
2. Add recipients on the **Recipients** page.
3. Add, edit, filter, or delete payments on the **Payments** page.
4. A recipient cannot be deleted while payment records refer to them. Delete
   those payments first if you no longer need them.
5. View overall, per-recipient, and monthly totals on the **Summary** page.

## Administrator and recipient roles

Set these environment variables before starting the app to create or identify
the initial administrator:

```powershell
$env:ADMIN_USERNAME = 'admin'
$env:ADMIN_PASSWORD = 'a-long-admin-password'
```

The environment administrator can:

- Send and monitor money entries.
- Manage recipient contact records and recipient login accounts.
- View all payment totals and summaries.
- Read recipient judgments, explanations, and supporting files.
- Mark submitted judgments as reviewed.

An administrator can promote one of their recipient login accounts from the
**Recipient accounts** page using **Make administrator**. The promoted account
keeps its existing login and must sign in again before administrator access
takes effect. Its existing submissions remain assigned to the administrator
they were originally sent to.

Public registration creates a recipient account. An administrator can also
create recipient accounts directly. New recipient accounts start inactive;
the assigned administrator can activate or deactivate them from the
**Recipient accounts** page. Only active recipients' profile names and pictures
are visible to that administrator. Deactivation hides profile details but does
not prevent the recipient from signing in or submitting judgments.

Recipients can edit their username and display name and upload a PNG or JPEG
profile picture from **My profile**. Pictures are resized, stored outside
`static/`, and served only to the recipient and their assigned administrator
while the profile is active. Existing recipient accounts are marked active
during the database migration so their profiles remain visible.

Recipients cannot open payment,
recipient-management, summary, or administrator routes.

All signed-in users can start direct or group conversations with other approved,
enabled accounts. Conversation members alone can read its messages. The
Notifications link counts unread conversations; administrators also see
pending submissions and signup approvals in that count. Opening a conversation
marks its current messages as read.

The configured main administrator can disable or restore login access for
approved accounts from **Admin accounts**. Disabling an account keeps its
payments, submissions, and conversation history; it does not delete records.
The configured main administrator account cannot be disabled from the app.

On the **My submissions** page, a recipient can:

- Write a status judgment, explanation, or essay.
- Upload PDF, PNG/JPG, DOC/DOCX, TXT, or CSV files up to 10 MB.
- Optionally link the submission to a matching payment.
- View submission status and download their own files.

Submitted files are stored in `private_submissions/` rather than `static/`.
The download route allows only the submitting recipient and its assigned
administrator to access a file.

Every recipient and payment is associated with its account. Database queries
scope records to the signed-in user. Passwords are stored as Werkzeug hashes,
and forms use Flask-WTF CSRF protection.

## CSV format

Use **Download CSV template** on the Payments page for a header row with these
columns:

```text
recipient,amount,date,payment_method,note
```

- `recipient` must match one of your recipient names. Matching ignores case
  and surrounding spaces; duplicate recipient names are considered ambiguous.
- `amount` must be a positive number.
- `date` must be a valid date in `YYYY-MM-DD` format.
- `payment_method` must be `Mobile money`, `Bank`, or `Cash`.
- `note` is optional and can contain commas when correctly quoted by a CSV
  editor.

Imports are limited to 2 MB and 5,000 payment rows. The entire file is
validated before any rows are saved; if a row is invalid, no rows from that
file are imported. **Export all payments** downloads the signed-in user's
payment history as CSV.

## Database and backups

The database is created automatically at `site.db` in this folder. It contains
the `users`, `recipients`, `payments`, and `submissions` tables. The summary
chart images are saved in `private_charts/`, submitted files in
`private_submissions/`, and profile pictures in `private_profile_pictures/`.
These files are delivered only through login-protected routes.

To make a consistent SQLite backup while the app is running, open a second
PowerShell window in this folder and run:

```powershell
New-Item -ItemType Directory -Force -Path backups | Out-Null
$backupName = "site-backup-$((Get-Date).ToString('yyyyMMdd-HHmmss')).db"
$backupPath = Join-Path 'backups' $backupName
python -c "import sqlite3,sys; source=sqlite3.connect('site.db'); destination=sqlite3.connect(sys.argv[1]); source.backup(destination); destination.close(); source.close()" $backupPath
```

Keep backup files somewhere safe and separate from the working database. To
restore a backup, stop the app first, preserve the current `site.db`, and copy
the chosen backup over it.
