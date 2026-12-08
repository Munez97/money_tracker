"""Authentication and application routes for the money tracker."""

# ============================================================================
# Imports and third-party setup
# ============================================================================
# Standard-library modules provide file, CSV, date, and database support.
# Flask and its extensions provide routing, forms, sessions, and CSRF protection.
import csv
import io
import math
import os
import sqlite3
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from contextlib import closing
from functools import wraps
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from flask import (
    Flask,
    abort,
    flash,
    g,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_wtf import FlaskForm
from flask_wtf.csrf import CSRFProtect
from flask_wtf.file import FileAllowed, FileField, FileRequired
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from wtforms import (
    DateField,
    DecimalField,
    PasswordField,
    SelectField,
    SelectMultipleField,
    StringField,
    SubmitField,
    TextAreaField,
)
from wtforms.validators import DataRequired, Length, ValidationError


# ============================================================================
# Flask application configuration
# ============================================================================
# Keep templates, CSS, and the database together in the money_tracker folder.
PROJECT_DIR = Path(__file__).with_name("money_tracker")
app = Flask(
    __name__,
    template_folder=str(PROJECT_DIR / "templates"),
    static_folder=str(PROJECT_DIR / "static"),
)

# Never store a production secret key in this source file.
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")
if not app.config["SECRET_KEY"]:
    raise RuntimeError(
        "Set the SECRET_KEY environment variable before starting the app."
    )
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get(
        "SESSION_COOKIE_SECURE", ""
    ).strip().lower() in {"1", "true", "yes"},
)
CSRFProtect(app)

DATABASE = PROJECT_DIR / "site.db"
CHART_DIR = PROJECT_DIR / "private_charts"
SUBMISSION_DIR = PROJECT_DIR / "private_submissions"
PROFILE_PICTURE_DIR = PROJECT_DIR / "private_profile_pictures"
PAYMENT_METHODS = ("Mobile money", "Bank", "Cash")
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
SUBMISSION_FILE_EXTENSIONS = ("pdf", "png", "jpg", "jpeg", "doc", "docx", "txt", "csv")
VALID_ROLES = ("admin", "recipient")


# ============================================================================
# Form definitions
# ============================================================================
# Flask-WTF forms validate user input and include CSRF tokens in each form.
class RegisterForm(FlaskForm):
    """Fields and validation rules for a new account."""

    username = StringField(
        "Username",
        validators=[DataRequired(), Length(min=3, max=80)],
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired(), Length(min=8, max=128)],
    )
    recipient_name = StringField(
        "Display name",
        validators=[DataRequired(), Length(min=2, max=100)],
    )
    submit = SubmitField("Create account")


class LoginForm(FlaskForm):
    """Fields and validation rules for signing in."""

    username = StringField("Username", validators=[DataRequired()])
    password = PasswordField("Password", validators=[DataRequired()])
    submit = SubmitField("Sign in")


class RecipientForm(FlaskForm):
    """Fields and validation rules for a recipient's contact details."""

    name = StringField(
        "Name",
        validators=[DataRequired(), Length(max=100)],
    )
    phone = StringField("Phone", validators=[Length(max=40)])
    notes = TextAreaField("Notes", validators=[Length(max=1000)])
    submit = SubmitField("Save recipient")


def validate_positive_amount(form, field):
    """Reject zero, negative, non-finite, and non-storable payment values."""
    amount = field.data
    if amount is not None and (
        not amount.is_finite()
        or amount <= Decimal("0")
        or not math.isfinite(float(amount))
    ):
        raise ValidationError("Enter an amount greater than zero.")


class PaymentForm(FlaskForm):
    """Fields and validation rules for a payment record."""

    recipient_id = SelectField(
        "Recipient",
        coerce=int,
        validators=[DataRequired()],
    )
    amount = DecimalField(
        "Amount",
        validators=[DataRequired(), validate_positive_amount],
    )
    payment_date = DateField(
        "Date",
        format="%Y-%m-%d",
        validators=[DataRequired()],
    )
    payment_method = SelectField(
        "Payment method",
        choices=[(method, method) for method in PAYMENT_METHODS],
        validators=[DataRequired()],
    )
    note = TextAreaField("Note", validators=[Length(max=1000)])
    submit = SubmitField("Save payment")


class PaymentImportForm(FlaskForm):
    """Validate the uploaded CSV file before it is read."""

    file = FileField(
        "CSV file",
        validators=[
            FileRequired(message="Choose a CSV file to import."),
            FileAllowed(["csv"], message="Choose a file with a .csv extension."),
        ],
    )
    submit = SubmitField("Import CSV")


class SubmissionForm(FlaskForm):
    """A recipient's written judgment and optional supporting file."""

    judgment = TextAreaField(
        "Status judgment or explanation",
        validators=[Length(max=5000)],
    )
    payment_id = SelectField(
        "Related payment (optional)",
        coerce=int,
        choices=[],
    )
    file = FileField(
        "Supporting file",
        validators=[
            FileAllowed(
                list(SUBMISSION_FILE_EXTENSIONS),
                "Choose PDF, image, Word, text, or CSV.",
            )
        ],
    )
    submit = SubmitField("Submit")


class RecipientAccountForm(FlaskForm):
    """Create a recipient login account as an administrator."""

    username = StringField(
        "Username",
        validators=[DataRequired(), Length(min=3, max=80)],
    )
    recipient_name = StringField(
        "Display name",
        validators=[DataRequired(), Length(min=2, max=100)],
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired(), Length(min=8, max=128)],
    )
    submit = SubmitField("Create recipient account")


class AdminAccountForm(FlaskForm):
    """Create an administrator login account."""

    username = StringField(
        "Username",
        validators=[DataRequired(), Length(min=3, max=80)],
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired(), Length(min=8, max=128)],
    )
    submit = SubmitField("Create administrator account")


class RecipientProfileForm(FlaskForm):
    """Fields a recipient can edit on their own profile."""

    username = StringField(
        "Username",
        validators=[DataRequired(), Length(min=3, max=80)],
    )
    recipient_name = StringField(
        "Display name",
        validators=[DataRequired(), Length(min=2, max=100)],
    )
    profile_picture = FileField(
        "Profile picture",
        validators=[
            FileAllowed(["png", "jpg", "jpeg"], "Choose a PNG or JPEG image.")
        ],
    )
    submit = SubmitField("Save profile")


class ConversationForm(FlaskForm):
    """Create a private direct or group conversation."""

    title = StringField("Group name (optional)", validators=[Length(max=100)])
    participants = SelectMultipleField(
        "Add people",
        coerce=int,
        validators=[DataRequired(message="Choose at least one person to chat with.")],
    )
    submit = SubmitField("Start conversation")


class ChatMessageForm(FlaskForm):
    """Send a message to the current conversation."""

    body = TextAreaField(
        "Message",
        validators=[DataRequired(), Length(max=2000)],
    )
    submit = SubmitField("Send")


# ============================================================================
# Database helpers and private-file helpers
# ============================================================================
# Database helpers open one connection per request and close it afterwards.
def get_db():
    """Return this request's SQLite connection, creating it when needed."""
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(error=None):
    """Close the request's database connection after Flask finishes."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.errorhandler(RequestEntityTooLarge)
def handle_large_upload(error):
    """Return a friendly message when a request exceeds the upload limit."""
    flash("The uploaded file is larger than the 10 MB limit.", "error")
    return redirect(request.referrer or url_for("dashboard"))


def store_profile_picture(uploaded):
    """Validate and store a resized profile image as a private PNG."""
    try:
        with Image.open(uploaded.stream) as source:
            if source.format not in ("PNG", "JPEG"):
                raise ValueError("Choose a valid PNG or JPEG image.")
            if source.width > 4096 or source.height > 4096:
                raise ValueError(
                    "Profile pictures must be no larger than 4096 pixels per side."
                )
            image = ImageOps.exif_transpose(source)
            image.thumbnail((512, 512))
            if image.mode not in ("RGB", "RGBA"):
                has_alpha = "A" in image.getbands() or "transparency" in image.info
                image = image.convert("RGBA" if has_alpha else "RGB")

            PROFILE_PICTURE_DIR.mkdir(parents=True, exist_ok=True)
            filename = uuid.uuid4().hex + ".png"
            image.save(PROFILE_PICTURE_DIR / filename, format="PNG", optimize=True)
            return filename
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Choose a valid PNG or JPEG image.") from error


def remove_profile_picture(filename):
    """Remove a previously stored private profile picture."""
    if not filename or Path(filename).name != filename:
        return
    try:
        (PROFILE_PICTURE_DIR / filename).unlink(missing_ok=True)
    except OSError:
        app.logger.exception("Unable to remove an old profile picture.")


def init_db():
    """Create and migrate account, payment, submission, and chat tables."""
    PROJECT_DIR.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATABASE)) as db, db:
        # CREATE TABLE IF NOT EXISTS is safe for both first-time setup and restarts.
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'admin',
                recipient_name TEXT NOT NULL DEFAULT '',
                admin_id INTEGER,
                profile_picture TEXT NOT NULL DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 0,
                account_approved INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (admin_id) REFERENCES users(id)
            )
        """)
        existing_columns = {
            row[1] for row in db.execute("PRAGMA table_info(users)").fetchall()
        }
        # Incremental column checks migrate databases created by earlier versions.
        if "role" not in existing_columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'admin'"
            )
        if "recipient_name" not in existing_columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN recipient_name TEXT NOT NULL DEFAULT ''"
            )
        if "admin_id" not in existing_columns:
            db.execute("ALTER TABLE users ADD COLUMN admin_id INTEGER")
        if "profile_picture" not in existing_columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN profile_picture TEXT NOT NULL DEFAULT ''"
            )
        if "is_active" not in existing_columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 0"
            )
            db.execute("UPDATE users SET is_active = 1 WHERE role = 'recipient'")
        if "account_approved" not in existing_columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN account_approved INTEGER NOT NULL DEFAULT 1"
            )
        if "account_disabled" not in existing_columns:
            db.execute(
                "ALTER TABLE users ADD COLUMN account_disabled INTEGER NOT NULL DEFAULT 0"
            )
        db.execute(
            "UPDATE users SET role = 'admin' WHERE role IS NULL OR role = ''"
        )
        db.execute("""
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient_id INTEGER NOT NULL,
                admin_id INTEGER NOT NULL,
                payment_id INTEGER,
                judgment TEXT NOT NULL DEFAULT '',
                file_name TEXT NOT NULL DEFAULT '',
                stored_file TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                FOREIGN KEY (recipient_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (admin_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (payment_id) REFERENCES payments(id) ON DELETE SET NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS recipients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE (id, user_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                recipient_id INTEGER NOT NULL,
                amount REAL NOT NULL CHECK (amount > 0),
                payment_date TEXT NOT NULL,
                payment_method TEXT NOT NULL CHECK (
                    payment_method IN ('Mobile money', 'Bank', 'Cash')
                ),
                note TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (recipient_id, user_id)
                    REFERENCES recipients(id, user_id)
                    ON DELETE RESTRICT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL DEFAULT '',
                created_by INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS conversation_members (
                conversation_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                last_read_message_id INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (conversation_id, user_id),
                FOREIGN KEY (conversation_id) REFERENCES conversations(id)
                    ON DELETE CASCADE,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL,
                sender_id INTEGER,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id)
                    ON DELETE CASCADE,
                FOREIGN KEY (sender_id) REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        admin_username = os.environ.get("ADMIN_USERNAME", "").strip()
        admin_password = os.environ.get("ADMIN_PASSWORD", "")
        if admin_username or admin_password:
            if not admin_username or not admin_password:
                raise RuntimeError(
                    "Set both ADMIN_USERNAME and ADMIN_PASSWORD for the administrator."
                )
            if len(admin_username) < 3:
                raise RuntimeError(
                    "ADMIN_USERNAME must contain at least 3 characters."
                )
            if len(admin_password) < 8:
                raise RuntimeError(
                    "ADMIN_PASSWORD must contain at least 8 characters."
                )
            existing_admin = db.execute(
                "SELECT id, role FROM users WHERE username = ?",
                (admin_username,),
            ).fetchone()
            if existing_admin is None:
                db.execute(
                    """
                    INSERT INTO users (
                        username, password_hash, role, recipient_name, admin_id
                    )
                    VALUES (?, ?, 'admin', '', NULL)
                    """,
                    (
                        admin_username,
                        generate_password_hash(admin_password),
                    ),
                )
            elif existing_admin[1] != "admin":
                raise RuntimeError(
                    "ADMIN_USERNAME belongs to a recipient account."
                )


# ============================================================================
# Authentication and authorization decorators
# ============================================================================
# This decorator protects pages that should only be available after login.
def login_required(view):
    """Redirect visitors to login unless their session contains a user id."""

    @wraps(view)
    def wrapped_view(**kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        account = get_db().execute(
            "SELECT account_disabled FROM users WHERE id = ?",
            (session["user_id"],),
        ).fetchone()
        if account is None or account["account_disabled"]:
            session.clear()
            flash("This account has been disabled.", "error")
            return redirect(url_for("login"))
        return view(**kwargs)

    return wrapped_view


# This decorator is used after login_required for admin-only routes.
def role_required(*allowed_roles):
    """Allow a route only for users whose session role is in allowed_roles."""

    def decorator(view):
        @wraps(view)
        def wrapped_view(**kwargs):
            if session.get("role") not in allowed_roles:
                flash("You do not have permission to open that page.", "error")
                return redirect(url_for("dashboard"))
            return view(**kwargs)

        return wrapped_view

    return decorator


def main_admin_required(view):
    """Allow only the configured bootstrap administrator to manage admins."""

    @wraps(view)
    def wrapped_view(**kwargs):
        configured_admin = os.environ.get("ADMIN_USERNAME", "").strip()
        if not configured_admin:
            abort(403)
        main_admin = get_db().execute(
            "SELECT id FROM users WHERE username = ? AND role = 'admin'",
            (configured_admin,),
        ).fetchone()
        if main_admin is None or main_admin["id"] != session.get("user_id"):
            abort(403)
        return view(**kwargs)

    return wrapped_view


@app.context_processor
def inject_main_admin_flag():
    """Expose whether the signed-in user is the configured bootstrap admin."""
    configured_admin = os.environ.get("ADMIN_USERNAME", "").strip()
    unread_chat_count = 0
    pending_submission_count = 0
    pending_signup_count = 0
    if session.get("user_id"):
        db = get_db()
        user_id = session["user_id"]
        unread_chat_count = db.execute(
            """
            SELECT COUNT(*)
            FROM conversation_members AS cm
            WHERE cm.user_id = ?
                AND EXISTS (
                    SELECT 1
                    FROM chat_messages AS m
                    WHERE m.conversation_id = cm.conversation_id
                        AND m.id > cm.last_read_message_id
                        AND (m.sender_id IS NULL OR m.sender_id != cm.user_id)
                )
            """,
            (user_id,),
        ).fetchone()[0]
        if session.get("role") == "admin":
            pending_submission_count = db.execute(
                """
                SELECT COUNT(*) FROM submissions
                WHERE admin_id = ? AND status = 'pending'
                """,
                (user_id,),
            ).fetchone()[0]
            pending_signup_count = db.execute(
                """
                SELECT COUNT(*) FROM users
                WHERE role = 'recipient' AND account_approved = 0
                    AND account_disabled = 0
                """
            ).fetchone()[0]
    notification_count = (
        unread_chat_count + pending_submission_count + pending_signup_count
    )
    return {
        "is_main_admin": bool(
            configured_admin and session.get("username") == configured_admin
        ),
        "unread_chat_count": unread_chat_count,
        "pending_submission_count": pending_submission_count,
        "pending_signup_count": pending_signup_count,
        "notification_count": notification_count,
    }


# The home route is private and forwards signed-in users to their dashboard.
@app.route("/")
@login_required
def index():
    """Send signed-in users to their protected dashboard."""
    return redirect(url_for("dashboard"))


# ============================================================================
# Public authentication and recipient profile routes
# ============================================================================
# Registration stores a Werkzeug password hash, never the original password.
@app.route("/register", methods=["GET", "POST"])
def register():
    """Create an account after validating the submitted form."""
    form = RegisterForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        recipient_name = form.recipient_name.data.strip()
        if len(username) < 3:
            flash("Username must contain at least 3 non-space characters.", "error")
            return render_template("register.html", form=form)
        if len(recipient_name) < 2:
            flash("Enter a display name with at least 2 characters.", "error")
            return render_template("register.html", form=form)

        db = get_db()
        configured_admin = os.environ.get("ADMIN_USERNAME", "").strip()
        if configured_admin:
            assigned_admin = db.execute(
                """
                SELECT id
                FROM users
                WHERE role = 'admin' AND username = ?
                ORDER BY id
                LIMIT 1
                """,
                (configured_admin,),
            ).fetchone()
        else:
            assigned_admin = db.execute(
                "SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1"
            ).fetchone()
        if assigned_admin is None:
            flash("An administrator account is not available yet.", "error")
            return render_template("register.html", form=form)
        try:
            db.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, recipient_name, admin_id,
                    is_active, account_approved
                )
                VALUES (?, ?, 'recipient', ?, ?, 0, 0)
                """,
                (
                    username,
                    generate_password_hash(form.password.data),
                    recipient_name,
                    assigned_admin["id"],
                ),
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            flash("That username is already in use.", "error")
            return render_template("register.html", form=form)

        flash(
            "Your account is awaiting administrator approval before you can sign in.",
            "success",
        )
        return redirect(url_for("login"))

    return render_template("register.html", form=form)


# Login checks a stored password hash and regenerates the session on success.
@app.route("/login", methods=["GET", "POST"])
def login():
    """Verify credentials and begin a signed-in session."""
    form = LoginForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        user = get_db().execute(
            """
            SELECT id, username, password_hash, role, account_approved,
                   account_disabled
            FROM users
            WHERE username = ?
            """,
            (username,),
        ).fetchone()

        if user is None or not check_password_hash(
            user["password_hash"], form.password.data
        ):
            flash("The username or password was not recognized.", "error")
        elif user["account_disabled"]:
            flash("This account has been disabled. Contact an administrator.", "error")
        elif not user["account_approved"]:
            flash(
                "Your account is awaiting administrator approval before you can sign in.",
                "error",
            )
        else:
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            role = user["role"] if "role" in user.keys() else "admin"
            session["role"] = role if role in VALID_ROLES else "recipient"
            return redirect(url_for("dashboard"))

    return render_template("login.html", form=form)


# Sign-out is a protected POST request, so it is covered by CSRF protection.
@app.route("/logout", methods=["POST"])
@login_required
def logout():
    """End the current session."""
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("login"))


@app.route("/profile", methods=["GET", "POST"])
@login_required
@role_required("recipient")
def recipient_profile():
    """Let a recipient update their username, display name, and picture."""
    db = get_db()
    account = db.execute(
        """
        SELECT id, username, recipient_name, profile_picture, is_active
        FROM users
        WHERE id = ? AND role = 'recipient'
        """,
        (session["user_id"],),
    ).fetchone()
    if account is None:
        session.clear()
        return redirect(url_for("login"))

    form = RecipientProfileForm()
    if request.method == "GET":
        form.username.data = account["username"]
        form.recipient_name.data = account["recipient_name"]

    if form.validate_on_submit():
        username = form.username.data.strip()
        recipient_name = form.recipient_name.data.strip()
        if len(username) < 3:
            flash("Username must contain at least 3 non-space characters.", "error")
            return render_template("profile.html", form=form, account=account)
        if len(recipient_name) < 2:
            flash("Enter a display name with at least 2 characters.", "error")
            return render_template("profile.html", form=form, account=account)

        uploaded = form.profile_picture.data
        new_picture = ""
        profile_picture = account["profile_picture"]
        if uploaded is not None and uploaded.filename:
            uploaded.stream.seek(0, os.SEEK_END)
            image_size = uploaded.stream.tell()
            uploaded.stream.seek(0)
            if image_size > 5 * 1024 * 1024:
                flash("Profile pictures must be 5 MB or smaller.", "error")
                return render_template("profile.html", form=form, account=account)
            try:
                new_picture = store_profile_picture(uploaded)
            except ValueError as error:
                flash(str(error), "error")
                return render_template("profile.html", form=form, account=account)
            profile_picture = new_picture

        try:
            cursor = db.execute(
                """
                UPDATE users
                SET username = ?, recipient_name = ?, profile_picture = ?
                WHERE id = ? AND role = 'recipient'
                """,
                (username, recipient_name, profile_picture, session["user_id"]),
            )
            if cursor.rowcount == 0:
                db.rollback()
                remove_profile_picture(new_picture)
                session.clear()
                flash("This account is no longer a recipient account.", "error")
                return redirect(url_for("login"))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            remove_profile_picture(new_picture)
            flash("That username is already in use.", "error")
            return render_template("profile.html", form=form, account=account)

        session["username"] = username
        if new_picture and account["profile_picture"]:
            remove_profile_picture(account["profile_picture"])
        flash("Your profile has been updated.", "success")
        return redirect(url_for("recipient_profile"))

    return render_template("profile.html", form=form, account=account)


@app.route("/profile-picture/<int:account_id>")
@login_required
def recipient_profile_picture(account_id):
    """Serve a profile picture only to its recipient or active assigned admin."""
    account = get_db().execute(
        """
        SELECT id, role, admin_id, is_active, profile_picture
        FROM users
        WHERE id = ?
        """,
        (account_id,),
    ).fetchone()
    if account is None or not account["profile_picture"]:
        abort(404)

    is_owner = (
        account["id"] == session["user_id"]
        and account["role"] == "recipient"
        and session.get("role") == "recipient"
    )
    is_assigned_admin = (
        session.get("role") == "admin"
        and account["role"] == "recipient"
        and account["admin_id"] == session["user_id"]
        and account["is_active"] == 1
    )
    filename = account["profile_picture"]
    if not (is_owner or is_assigned_admin) or Path(filename).name != filename:
        abort(404)

    picture_path = PROFILE_PICTURE_DIR / filename
    if not picture_path.is_file():
        abort(404)
    response = send_file(picture_path, mimetype="image/png", conditional=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


# The dashboard is a protected landing page until later features are added.
@app.route("/dashboard")
@login_required
def dashboard():
    """Show the signed-in user's workspace."""
    return render_template("dashboard.html")


def conversation_summary_query():
    """Return a query for conversations visible to the signed-in user."""
    return """
        SELECT c.id, c.title, c.created_at,
               (
                   SELECT group_concat(
                       COALESCE(NULLIF(u.recipient_name, ''), u.username), ', '
                   )
                   FROM conversation_members AS other_cm
                   JOIN users AS u ON u.id = other_cm.user_id
                   WHERE other_cm.conversation_id = c.id
                       AND other_cm.user_id != ?
               ) AS participant_names,
               (
                   SELECT m.body
                   FROM chat_messages AS m
                   WHERE m.conversation_id = c.id
                   ORDER BY m.id DESC
                   LIMIT 1
               ) AS last_message,
               (
                   SELECT m.created_at
                   FROM chat_messages AS m
                   WHERE m.conversation_id = c.id
                   ORDER BY m.id DESC
                   LIMIT 1
               ) AS last_message_at,
               (
                   SELECT COUNT(*)
                   FROM chat_messages AS m
                   JOIN conversation_members AS own_cm
                     ON own_cm.conversation_id = m.conversation_id
                    AND own_cm.user_id = ?
                   WHERE m.conversation_id = c.id
                       AND m.id > own_cm.last_read_message_id
                       AND (m.sender_id IS NULL OR m.sender_id != own_cm.user_id)
               ) AS unread_count
        FROM conversations AS c
        JOIN conversation_members AS cm
          ON cm.conversation_id = c.id AND cm.user_id = ?
        ORDER BY COALESCE(last_message_at, c.created_at) DESC, c.id DESC
    """


@app.route("/messages", methods=["GET", "POST"])
@login_required
def messages():
    """List conversations and create a private direct or group conversation."""
    db = get_db()
    user_id = session["user_id"]
    form = ConversationForm()
    people = db.execute(
        """
        SELECT id, username, recipient_name, role
        FROM users
        WHERE id != ? AND account_approved = 1 AND account_disabled = 0
        ORDER BY role, COALESCE(NULLIF(recipient_name, ''), username) COLLATE NOCASE
        """,
        (user_id,),
    ).fetchall()
    form.participants.choices = [
        (
            person["id"],
            "{} ({})".format(
                person["recipient_name"] or person["username"],
                person["role"],
            ),
        )
        for person in people
    ]

    if form.validate_on_submit():
        selected_ids = list(dict.fromkeys(form.participants.data))
        valid_ids = {
            row["id"]
            for row in db.execute(
                """
                SELECT id FROM users
                WHERE account_approved = 1 AND account_disabled = 0
                """
            ).fetchall()
        }
        if user_id in selected_ids or not set(selected_ids).issubset(valid_ids):
            flash("One or more selected accounts are unavailable.", "error")
        else:
            created_at = datetime.now().isoformat(timespec="seconds")
            cursor = db.execute(
                """
                INSERT INTO conversations (title, created_by, created_at)
                VALUES (?, ?, ?)
                """,
                (form.title.data.strip(), user_id, created_at),
            )
            conversation_id = cursor.lastrowid
            db.executemany(
                """
                INSERT INTO conversation_members (conversation_id, user_id)
                VALUES (?, ?)
                """,
                [
                    (conversation_id, participant_id)
                    for participant_id in [user_id, *selected_ids]
                ],
            )
            db.commit()
            return redirect(
                url_for("open_conversation", conversation_id=conversation_id)
            )

    conversations = db.execute(
        conversation_summary_query(),
        (user_id, user_id, user_id),
    ).fetchall()
    return render_template(
        "messages.html",
        form=form,
        people=people,
        conversations=conversations,
    )


@app.route("/messages/<int:conversation_id>", methods=["GET", "POST"])
@login_required
def open_conversation(conversation_id):
    """Read or send messages in a conversation the current user belongs to."""
    db = get_db()
    user_id = session["user_id"]
    conversation = db.execute(
        """
        SELECT c.id, c.title, c.created_at
        FROM conversations AS c
        JOIN conversation_members AS cm
          ON cm.conversation_id = c.id AND cm.user_id = ?
        WHERE c.id = ?
        """,
        (user_id, conversation_id),
    ).fetchone()
    if conversation is None:
        abort(404)

    form = ChatMessageForm()
    if form.validate_on_submit():
        db.execute(
            """
            INSERT INTO chat_messages (conversation_id, sender_id, body, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                conversation_id,
                user_id,
                form.body.data.strip(),
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        db.commit()
        return redirect(
            url_for("open_conversation", conversation_id=conversation_id)
        )

    last_message = db.execute(
        "SELECT COALESCE(MAX(id), 0) FROM chat_messages WHERE conversation_id = ?",
        (conversation_id,),
    ).fetchone()[0]
    db.execute(
        """
        UPDATE conversation_members
        SET last_read_message_id = ?
        WHERE conversation_id = ? AND user_id = ?
        """,
        (last_message, conversation_id, user_id),
    )
    db.commit()

    people = db.execute(
        """
        SELECT COALESCE(NULLIF(u.recipient_name, ''), u.username) AS display_name
        FROM conversation_members AS cm
        JOIN users AS u ON u.id = cm.user_id
        WHERE cm.conversation_id = ? AND cm.user_id != ?
        ORDER BY display_name COLLATE NOCASE
        """,
        (conversation_id, user_id),
    ).fetchall()
    message_rows = db.execute(
        """
        SELECT m.id, m.body, m.created_at, m.sender_id,
               COALESCE(NULLIF(u.recipient_name, ''), u.username) AS sender_name,
               u.username AS sender_username
        FROM chat_messages AS m
        LEFT JOIN users AS u ON u.id = m.sender_id
        WHERE m.conversation_id = ?
        ORDER BY m.id
        """,
        (conversation_id,),
    ).fetchall()
    title = conversation["title"] or ", ".join(
        person["display_name"] for person in people
    )
    return render_template(
        "conversation.html",
        conversation=conversation,
        conversation_title=title or "Conversation",
        messages=message_rows,
        form=form,
    )


@app.route("/notifications")
@login_required
def notifications():
    """Show unread conversations and outstanding administrator work."""
    db = get_db()
    user_id = session["user_id"]
    unread_conversations = db.execute(
        conversation_summary_query(),
        (user_id, user_id, user_id),
    ).fetchall()
    unread_conversations = [
        conversation
        for conversation in unread_conversations
        if conversation["unread_count"]
    ]

    pending_submissions = []
    pending_signups = []
    if session.get("role") == "admin":
        pending_submissions = db.execute(
            """
            SELECT s.id, s.created_at,
                   COALESCE(NULLIF(u.recipient_name, ''), u.username) AS recipient_name
            FROM submissions AS s
            JOIN users AS u ON u.id = s.recipient_id
            WHERE s.admin_id = ? AND s.status = 'pending'
            ORDER BY s.created_at DESC, s.id DESC
            """,
            (user_id,),
        ).fetchall()
        pending_signups = db.execute(
            """
            SELECT id, username, recipient_name
            FROM users
            WHERE role = 'recipient' AND account_approved = 0
                AND account_disabled = 0
            ORDER BY id
            """
        ).fetchall()

    return render_template(
        "notifications.html",
        unread_conversations=unread_conversations,
        pending_submissions=pending_submissions,
        pending_signups=pending_signups,
    )


# ============================================================================
# Administrator recipient-management routes
# ============================================================================
# Recipient routes only read or change rows owned by the current account.
@app.route("/recipients", methods=["GET", "POST"])
@login_required
@role_required("admin")
def recipients():
    """List this user's recipients and accept new ones."""
    form = RecipientForm()
    db = get_db()

    if form.validate_on_submit():
        name = form.name.data.strip()
        if not name:
            flash("Enter a recipient name.", "error")
        else:
            db.execute(
                """
                INSERT INTO recipients (user_id, name, phone, notes)
                VALUES (?, ?, ?, ?)
                """,
                (
                    session["user_id"],
                    name,
                    form.phone.data.strip(),
                    form.notes.data.strip(),
                ),
            )
            db.commit()
            flash("Recipient added.", "success")
            return redirect(url_for("recipients"))

    rows = db.execute(
        """
        SELECT id, name, phone, notes
        FROM recipients
        WHERE user_id = ?
        ORDER BY name COLLATE NOCASE, id
        """,
        (session["user_id"],),
    ).fetchall()
    return render_template("recipients.html", form=form, recipients=rows)


@app.route("/recipients/<int:recipient_id>/edit", methods=["GET", "POST"])
@login_required
@role_required("admin")
def edit_recipient(recipient_id):
    """Edit a recipient only when it belongs to the signed-in user."""
    db = get_db()
    recipient = db.execute(
        """
        SELECT id, name, phone, notes
        FROM recipients
        WHERE id = ? AND user_id = ?
        """,
        (recipient_id, session["user_id"]),
    ).fetchone()

    if recipient is None:
        flash("That recipient was not found.", "error")
        return redirect(url_for("recipients"))

    if request.method == "POST":
        form = RecipientForm()
    else:
        form = RecipientForm(data={
            "name": recipient["name"],
            "phone": recipient["phone"],
            "notes": recipient["notes"],
        })

    if form.validate_on_submit():
        name = form.name.data.strip()
        if not name:
            flash("Enter a recipient name.", "error")
        else:
            db.execute(
                """
                UPDATE recipients
                SET name = ?, phone = ?, notes = ?
                WHERE id = ? AND user_id = ?
                """,
                (
                    name,
                    form.phone.data.strip(),
                    form.notes.data.strip(),
                    recipient_id,
                    session["user_id"],
                ),
            )
            db.commit()
            flash("Recipient updated.", "success")
            return redirect(url_for("recipients"))

    return render_template(
        "recipients.html",
        form=form,
        recipients=[],
        recipient=recipient,
        editing=True,
    )


@app.route("/recipients/<int:recipient_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_recipient(recipient_id):
    """Delete an unused recipient; keep recipients with payment history."""
    db = get_db()
    recipient = db.execute(
        "SELECT id FROM recipients WHERE id = ? AND user_id = ?",
        (recipient_id, session["user_id"]),
    ).fetchone()

    if recipient is None:
        flash("That recipient was not found.", "error")
        return redirect(url_for("recipients"))

    payment = db.execute(
        """
        SELECT id
        FROM payments
        WHERE recipient_id = ? AND user_id = ?
        LIMIT 1
        """,
        (recipient_id, session["user_id"]),
    ).fetchone()
    if payment is not None:
        flash("This recipient has payments and cannot be deleted.", "error")
        return redirect(url_for("recipients"))

    try:
        db.execute(
            "DELETE FROM recipients WHERE id = ? AND user_id = ?",
            (recipient_id, session["user_id"]),
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        flash("This recipient has payments and cannot be deleted.", "error")
        return redirect(url_for("recipients"))

    flash("Recipient deleted.", "success")
    return redirect(url_for("recipients"))


# ============================================================================
# Payment management, CSV import/export, and summaries
# ============================================================================
# Payment forms only offer recipients owned by the signed-in user.
def make_payment_form(data=None):
    """Create a payment form with this user's recipient choices."""
    rows = get_db().execute(
        """
        SELECT id, name
        FROM recipients
        WHERE user_id = ?
        ORDER BY name COLLATE NOCASE, id
        """,
        (session["user_id"],),
    ).fetchall()
    form = PaymentForm(data=data)
    form.recipient_id.choices = [(row["id"], row["name"]) for row in rows]
    return form, rows


def parse_filter_date(value, label):
    """Return a normalized date filter, or show an error for invalid input."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except ValueError:
        flash("The " + label + " filter must be a valid date.", "error")
        return None


# Payment creation and listing support optional date and recipient filters.
@app.route("/payments", methods=["GET", "POST"])
@login_required
@role_required("admin")
def payments():
    """Add payments and show only records belonging to the current user."""
    form, recipient_rows = make_payment_form()
    db = get_db()

    if request.method == "POST" and not recipient_rows:
        flash("Add a recipient before recording a payment.", "error")
    elif form.validate_on_submit():
        db.execute(
            """
            INSERT INTO payments (
                user_id, recipient_id, amount, payment_date, payment_method, note
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session["user_id"],
                form.recipient_id.data,
                float(form.amount.data),
                form.payment_date.data.isoformat(),
                form.payment_method.data,
                form.note.data.strip(),
            ),
        )
        db.commit()
        flash("Payment recorded.", "success")
        return redirect(url_for("payments"))

    start_date = parse_filter_date(request.args.get("start_date", ""), "start date")
    end_date = parse_filter_date(request.args.get("end_date", ""), "end date")
    filter_start_date = start_date or ""
    filter_end_date = end_date or ""
    recipient_filter = request.args.get("recipient_id", "").strip()
    recipient_filter_id = None
    if recipient_filter:
        try:
            recipient_filter_id = int(recipient_filter)
        except ValueError:
            flash("Choose a valid recipient filter.", "error")
        else:
            if recipient_filter_id not in {row["id"] for row in recipient_rows}:
                flash("Choose a recipient from your list.", "error")
                recipient_filter_id = None

    if start_date and end_date and start_date > end_date:
        flash("The start date must be on or before the end date.", "error")
        start_date = None
        end_date = None
        filter_start_date = ""
        filter_end_date = ""

    payment_rows = db.execute(
        """
        SELECT p.id, p.amount, p.payment_date, p.payment_method, p.note,
               r.name AS recipient_name
        FROM payments AS p
        JOIN recipients AS r
          ON r.id = p.recipient_id AND r.user_id = p.user_id
        WHERE p.user_id = ?
          AND (? IS NULL OR p.payment_date >= ?)
          AND (? IS NULL OR p.payment_date <= ?)
          AND (? IS NULL OR p.recipient_id = ?)
        ORDER BY p.payment_date DESC, p.id DESC
        """,
        (
            session["user_id"],
            start_date,
            start_date,
            end_date,
            end_date,
            recipient_filter_id,
            recipient_filter_id,
        ),
    ).fetchall()

    return render_template(
        "payments.html",
        form=form,
        import_form=PaymentImportForm(),
        recipients=recipient_rows,
        payments=payment_rows,
        filters={
            "start_date": filter_start_date,
            "end_date": filter_end_date,
            "recipient_id": recipient_filter_id,
        },
        editing=False,
    )


@app.route("/payments/<int:payment_id>/edit", methods=["GET", "POST"])
@login_required
@role_required("admin")
def edit_payment(payment_id):
    """Edit a payment only if it and its recipient belong to this user."""
    db = get_db()
    payment = db.execute(
        """
        SELECT id, recipient_id, amount, payment_date, payment_method, note
        FROM payments
        WHERE id = ? AND user_id = ?
        """,
        (payment_id, session["user_id"]),
    ).fetchone()
    if payment is None:
        flash("That payment was not found.", "error")
        return redirect(url_for("payments"))

    if request.method == "POST":
        form, recipient_rows = make_payment_form()
    else:
        form, recipient_rows = make_payment_form(data={
            "recipient_id": payment["recipient_id"],
            "amount": Decimal(str(payment["amount"])),
            "payment_date": datetime.strptime(
                payment["payment_date"], "%Y-%m-%d"
            ).date(),
            "payment_method": payment["payment_method"],
            "note": payment["note"],
        })

    if form.validate_on_submit():
        db.execute(
            """
            UPDATE payments
            SET recipient_id = ?, amount = ?, payment_date = ?,
                payment_method = ?, note = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                form.recipient_id.data,
                float(form.amount.data),
                form.payment_date.data.isoformat(),
                form.payment_method.data,
                form.note.data.strip(),
                payment_id,
                session["user_id"],
            ),
        )
        db.commit()
        flash("Payment updated.", "success")
        return redirect(url_for("payments"))

    return render_template(
        "payments.html",
        form=form,
        import_form=PaymentImportForm(),
        recipients=recipient_rows,
        payments=[],
        payment_id=payment["id"],
        filters={"start_date": "", "end_date": "", "recipient_id": None},
        editing=True,
    )


@app.route("/payments/<int:payment_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_payment(payment_id):
    """Delete a payment only when it belongs to the current user."""
    db = get_db()
    cursor = db.execute(
        "DELETE FROM payments WHERE id = ? AND user_id = ?",
        (payment_id, session["user_id"]),
    )
    db.commit()
    if cursor.rowcount == 0:
        flash("That payment was not found.", "error")
    else:
        flash("Payment deleted.", "success")
    return redirect(url_for("payments"))


# CSV exports include only the signed-in user's payment history.
@app.route("/payments/export.csv")
@login_required
@role_required("admin")
def export_payments():
    """Download all of the current user's payments in spreadsheet format."""
    rows = get_db().execute(
        """
        SELECT r.name, p.amount, p.payment_date, p.payment_method, p.note
        FROM payments AS p
        JOIN recipients AS r
          ON r.id = p.recipient_id AND r.user_id = p.user_id
        WHERE p.user_id = ?
        ORDER BY p.payment_date DESC, p.id DESC
        """,
        (session["user_id"],),
    ).fetchall()

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["recipient", "amount", "date", "payment_method", "note"])
    for row in rows:
        writer.writerow([
            row["name"],
            str(row["amount"]),
            row["payment_date"],
            row["payment_method"],
            row["note"],
        ])

    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=payments.csv"
    return response


@app.route("/payments/import-template.csv")
@login_required
@role_required("admin")
def payment_import_template():
    """Download a blank CSV with the exact columns expected by imports."""
    output = io.StringIO(newline="")
    csv.writer(output).writerow([
        "recipient",
        "amount",
        "date",
        "payment_method",
        "note",
    ])
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = (
        "attachment; filename=payments_import_template.csv"
    )
    return response


@app.route("/payments/import", methods=["POST"])
@login_required
@role_required("admin")
def import_payments():
    """Validate a CSV completely before saving any of its payment rows."""
    form = PaymentImportForm()
    if not form.validate_on_submit():
        for error in form.file.errors:
            flash(error, "error")
        return redirect(url_for("payments"))

    form.file.data.stream.seek(0, os.SEEK_END)
    csv_size = form.file.data.stream.tell()
    form.file.data.stream.seek(0)
    if csv_size > 2 * 1024 * 1024:
        flash("The CSV file is larger than the 2 MB limit.", "error")
        return redirect(url_for("payments"))

    # Build a case-insensitive lookup for the administrator's recipient names.
    recipient_rows = get_db().execute(
        """
        SELECT id, name
        FROM recipients
        WHERE user_id = ?
        """,
        (session["user_id"],),
    ).fetchall()
    recipients_by_name = {}
    for recipient in recipient_rows:
        key = recipient["name"].strip().casefold()
        recipients_by_name.setdefault(key, []).append(recipient["id"])

    required_headers = {"recipient", "amount", "date", "payment_method"}
    allowed_headers = required_headers | {"note"}
    import_rows = []
    errors = []
    row_count = 0

    try:
        text_file = io.TextIOWrapper(
            form.file.data.stream,
            encoding="utf-8-sig",
            newline="",
        )
        reader = csv.DictReader(text_file)
        if not reader.fieldnames:
            flash("The CSV file is empty or has no header row.", "error")
            return redirect(url_for("payments"))

        headers = [header.strip().casefold() for header in reader.fieldnames]
        if len(headers) != len(set(headers)):
            flash("The CSV header contains duplicate column names.", "error")
            return redirect(url_for("payments"))
        missing_headers = required_headers - set(headers)
        extra_headers = set(headers) - allowed_headers
        if missing_headers or extra_headers:
            if missing_headers:
                errors.append(
                    "Missing columns: " + ", ".join(sorted(missing_headers)) + "."
                )
            if extra_headers:
                errors.append(
                    "Unexpected columns: " + ", ".join(sorted(extra_headers)) + "."
                )
            flash("CSV import failed. " + " ".join(errors), "error")
            return redirect(url_for("payments"))

        reader.fieldnames = headers
        payment_methods = {
            method.casefold(): method for method in PAYMENT_METHODS
        }

        # Validate every row into import_rows, but save nothing until the full file passes.
        for row_number, row in enumerate(reader, start=2):
            if not any(
                value and str(value).strip()
                for value in row.values()
            ):
                continue

            row_count += 1
            if row_count > 5000:
                errors.append("The CSV cannot contain more than 5,000 payment rows.")
                break

            row_errors = []
            if None in row:
                row_errors.append("has more values than the header")

            recipient_name = (row.get("recipient") or "").strip()
            matches = recipients_by_name.get(recipient_name.casefold(), [])
            if not recipient_name:
                row_errors.append("recipient is required")
            elif not matches:
                row_errors.append("recipient does not match your recipient list")
            elif len(matches) > 1:
                row_errors.append("recipient name is ambiguous; use a unique name")

            amount_text = (row.get("amount") or "").strip()
            try:
                amount = Decimal(amount_text)
                if (
                    not amount.is_finite()
                    or amount <= Decimal("0")
                    or not math.isfinite(float(amount))
                ):
                    row_errors.append("amount must be a positive number")
            except (InvalidOperation, ValueError):
                amount = None
                row_errors.append("amount must be a valid positive number")

            date_text = (row.get("date") or "").strip()
            try:
                payment_date = datetime.strptime(date_text, "%Y-%m-%d").date()
            except ValueError:
                payment_date = None
                row_errors.append("date must use YYYY-MM-DD and be valid")

            method_text = (row.get("payment_method") or "").strip()
            method = payment_methods.get(method_text.casefold())
            if method is None:
                row_errors.append(
                    "payment_method must be Mobile money, Bank, or Cash"
                )

            note = (row.get("note") or "").strip()
            if len(note) > 1000:
                row_errors.append("note must be 1,000 characters or fewer")

            if row_errors:
                errors.append(
                    "Row " + str(row_number) + ": " + "; ".join(row_errors) + "."
                )
            else:
                import_rows.append((
                    session["user_id"],
                    matches[0],
                    float(amount),
                    payment_date.isoformat(),
                    method,
                    note,
                ))
    except (csv.Error, UnicodeDecodeError):
        flash("The CSV file could not be read. Check its encoding and formatting.", "error")
        return redirect(url_for("payments"))

    if errors:
        message = "CSV import failed; no rows were saved. " + " ".join(errors[:10])
        if len(errors) > 10:
            message += " Fix the remaining errors and try again."
        flash(message, "error")
        return redirect(url_for("payments"))
    if not import_rows:
        flash("The CSV file contains no payment rows to import.", "error")
        return redirect(url_for("payments"))

    db = get_db()
    try:
        db.executemany(
            """
            INSERT INTO payments (
                user_id, recipient_id, amount, payment_date, payment_method, note
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            import_rows,
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        flash("The CSV import could not be saved because a record is no longer valid.", "error")
        return redirect(url_for("payments"))

    flash(str(len(import_rows)) + " payment rows imported.", "success")
    return redirect(url_for("payments"))


# Summary chart files stay outside the public static directory and use a
# per-user filename; the image route below also requires a signed-in session.
@app.route("/summary")
@login_required
@role_required("admin")
def summary():
    """Calculate this user's totals with pandas and save a monthly chart."""
    user_id = session["user_id"]
    db = get_db()
    recipient_rows = db.execute(
        """
        SELECT id, name
        FROM recipients
        WHERE user_id = ?
        ORDER BY name COLLATE NOCASE, id
        """,
        (user_id,),
    ).fetchall()
    payment_rows = db.execute(
        """
        SELECT p.recipient_id, r.name AS recipient_name,
               p.amount, p.payment_date
        FROM payments AS p
        JOIN recipients AS r
          ON r.id = p.recipient_id AND r.user_id = p.user_id
        WHERE p.user_id = ?
        ORDER BY p.payment_date, p.id
        """,
        (user_id,),
    ).fetchall()

    # DataFrames separate overall, per-recipient, and monthly totals from SQL storage.
    payments_df = pd.DataFrame(
        [dict(row) for row in payment_rows],
        columns=["recipient_id", "recipient_name", "amount", "payment_date"],
    )
    total_sent = float(payments_df["amount"].sum()) if not payments_df.empty else 0.0

    recipient_summary = pd.DataFrame(
        [
            {"recipient_id": row["id"], "recipient_name": row["name"]}
            for row in recipient_rows
        ],
        columns=["recipient_id", "recipient_name"],
    )
    if payments_df.empty:
        recipient_summary["total"] = 0.0
        recipient_summary["payment_count"] = 0
        recipient_summary["average"] = 0.0
    else:
        grouped_recipients = (
            payments_df.groupby(
                ["recipient_id", "recipient_name"],
                as_index=False,
            )
            .agg(
                total=("amount", "sum"),
                payment_count=("amount", "count"),
                average=("amount", "mean"),
            )
        )
        recipient_summary = recipient_summary.merge(
            grouped_recipients,
            on=["recipient_id", "recipient_name"],
            how="left",
        )
        recipient_summary[["total", "payment_count", "average"]] = (
            recipient_summary[["total", "payment_count", "average"]].fillna(0)
        )
        recipient_summary["payment_count"] = (
            recipient_summary["payment_count"].astype(int)
        )

    if payments_df.empty:
        monthly_totals = pd.DataFrame(columns=["month", "amount"])
    else:
        payments_df["month"] = pd.to_datetime(
            payments_df["payment_date"],
            format="%Y-%m-%d",
        ).dt.strftime("%Y-%m")
        monthly_totals = (
            payments_df.groupby("month", as_index=False)["amount"]
            .sum()
            .sort_values("month")
        )

    monthly_rows = monthly_totals.to_dict(orient="records")
    CHART_DIR.mkdir(parents=True, exist_ok=True)
    chart_file = CHART_DIR / ("monthly_totals_" + str(user_id) + ".png")
    figure, axis = plt.subplots(figsize=(9, 4.5))
    if monthly_totals.empty:
        axis.text(
            0.5,
            0.5,
            "No payments recorded yet",
            horizontalalignment="center",
            verticalalignment="center",
            transform=axis.transAxes,
            color="#66758a",
        )
        axis.set_axis_off()
    else:
        axis.bar(monthly_totals["month"], monthly_totals["amount"], color="#315fe8")
        axis.set_title("Payments sent by month")
        axis.set_xlabel("Month")
        axis.set_ylabel("Total sent")
        axis.grid(axis="y", alpha=0.2)
        axis.tick_params(axis="x", labelrotation=35)
    figure.tight_layout()
    figure.savefig(chart_file, format="png", dpi=150, bbox_inches="tight")
    plt.close(figure)

    return render_template(
        "summary.html",
        total_sent=total_sent,
        recipient_summaries=recipient_summary.to_dict(orient="records"),
        monthly_totals=monthly_rows,
        chart_version=chart_file.stat().st_mtime_ns,
    )


@app.route("/summary/chart.png")
@login_required
@role_required("admin")
def summary_chart():
    """Serve only the current user's saved summary chart."""
    chart_file = CHART_DIR / (
        "monthly_totals_" + str(session["user_id"]) + ".png"
    )
    if not chart_file.is_file():
        return make_response(
            "Summary chart is unavailable. Reload the summary page.",
            404,
        )
    response = send_file(chart_file, mimetype="image/png", conditional=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


# ============================================================================
# Submission, attachment, and review routes
# ============================================================================
# Recipients can submit written judgments and supporting files to their admin.
@app.route("/submissions", methods=["GET", "POST"])
@login_required
@role_required("recipient")
def submissions():
    """Create and list submissions for the signed-in recipient."""
    db = get_db()
    recipient = db.execute(
        "SELECT id, recipient_name, admin_id FROM users WHERE id = ?",
        (session["user_id"],),
    ).fetchone()
    if recipient is None:
        session.clear()
        return redirect(url_for("login"))

    admin_id = recipient["admin_id"]
    if admin_id is None:
        configured_admin = os.environ.get("ADMIN_USERNAME", "").strip()
        if configured_admin:
            admin = db.execute(
                "SELECT id FROM users WHERE role = 'admin' AND username = ?",
                (configured_admin,),
            ).fetchone()
        else:
            admin = db.execute(
                "SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1"
            ).fetchone()
        if admin is not None:
            admin_id = admin["id"]
            db.execute(
                "UPDATE users SET admin_id = ? WHERE id = ?",
                (admin_id, session["user_id"]),
            )
            db.commit()

    form = SubmissionForm()
    payment_rows = []
    if recipient["recipient_name"]:
        payment_rows = db.execute(
            """
            SELECT p.id, r.name, p.amount, p.payment_date
            FROM payments AS p
            JOIN recipients AS r
              ON r.id = p.recipient_id AND r.user_id = p.user_id
            WHERE p.user_id = ? AND lower(trim(r.name)) = lower(trim(?))
            ORDER BY p.payment_date DESC, p.id DESC
            """,
            (admin_id, recipient["recipient_name"]),
        ).fetchall()

    form.payment_id.choices = (
        [(0, "None")] +
        [
            (
                row["id"],
                row["payment_date"] + " - " + format(float(row["amount"]), ".2f"),
            )
            for row in payment_rows
        ]
    )

    if form.validate_on_submit():
        judgment = form.judgment.data.strip()
        uploaded = form.file.data
        if not judgment and uploaded is None:
            flash("Add a written judgment or upload a supporting file.", "error")
        elif admin_id is None:
            flash("No administrator is available to receive this submission.", "error")
        else:
            stored_file = ""
            original_name = ""
            if uploaded is not None:
                original_name = secure_filename(uploaded.filename)
                extension = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
                if extension not in SUBMISSION_FILE_EXTENSIONS:
                    flash("The uploaded file type is not allowed.", "error")
                    return render_template(
                        "submissions.html",
                        form=form,
                        payments=payment_rows,
                        submissions=[],
                        is_admin=False,
                    )
                uploaded.stream.seek(0, os.SEEK_END)
                uploaded_size = uploaded.stream.tell()
                uploaded.stream.seek(0)
                if uploaded_size == 0:
                    flash("The uploaded file is empty.", "error")
                    return render_template(
                        "submissions.html",
                        form=form,
                        payments=payment_rows,
                        submissions=[],
                        is_admin=False,
                    )
                if uploaded_size > 10 * 1024 * 1024:
                    flash("The uploaded file is larger than the 10 MB limit.", "error")
                    return render_template(
                        "submissions.html",
                        form=form,
                        payments=payment_rows,
                        submissions=[],
                        is_admin=False,
                    )

                SUBMISSION_DIR.mkdir(parents=True, exist_ok=True)
                stored_file = (
                    str(session["user_id"])
                    + "_"
                    + uuid.uuid4().hex
                    + (
                        "." + extension
                        if extension
                        else ""
                    )
                )
                uploaded.save(SUBMISSION_DIR / stored_file)

            selected_payment = form.payment_id.data
            if selected_payment == 0:
                selected_payment = None
            db.execute(
                """
                INSERT INTO submissions (
                    recipient_id, admin_id, payment_id, judgment,
                    file_name, stored_file, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    session["user_id"],
                    admin_id,
                    selected_payment,
                    judgment,
                    original_name,
                    stored_file,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            db.commit()
            flash("Your submission was sent to the administrator.", "success")
            return redirect(url_for("submissions"))

    rows = db.execute(
        """
        SELECT id, judgment, file_name, status, created_at, payment_id
        FROM submissions
        WHERE recipient_id = ?
        ORDER BY created_at DESC, id DESC
        """,
        (session["user_id"],),
    ).fetchall()
    return render_template(
        "submissions.html",
        form=form,
        payments=payment_rows,
        submissions=rows,
        is_admin=False,
    )


@app.route("/admin/submissions")
@login_required
@role_required("admin")
def admin_submissions():
    """Review submissions addressed to the signed-in administrator."""
    rows = get_db().execute(
        """
        SELECT s.id, s.judgment, s.file_name, s.status, s.created_at,
               s.recipient_id, u.username, u.recipient_name,
               s.payment_id
        FROM submissions AS s
        JOIN users AS u ON u.id = s.recipient_id
        WHERE s.admin_id = ?
        ORDER BY
            CASE s.status WHEN 'pending' THEN 0 ELSE 1 END,
            s.created_at DESC,
            s.id DESC
        """,
        (session["user_id"],),
    ).fetchall()
    return render_template(
        "submissions.html",
        form=None,
        payments=[],
        submissions=rows,
        is_admin=True,
    )


@app.route("/submissions/<int:submission_id>/download")
@login_required
def download_submission(submission_id):
    """Download a file only for its recipient or its assigned administrator."""
    submission = get_db().execute(
        """
        SELECT stored_file, file_name, recipient_id, admin_id
        FROM submissions
        WHERE id = ?
        """,
        (submission_id,),
    ).fetchone()
    if submission is None:
        flash("That submission was not found.", "error")
        return redirect(url_for("dashboard"))
    allowed = (
        session["role"] == "recipient"
        and submission["recipient_id"] == session["user_id"]
    ) or (
        session["role"] == "admin"
        and submission["admin_id"] == session["user_id"]
    )
    if not allowed or not submission["stored_file"]:
        flash("You cannot access that submitted file.", "error")
        return redirect(url_for("dashboard"))

    file_path = SUBMISSION_DIR / submission["stored_file"]
    if not file_path.is_file():
        flash("The submitted file is missing.", "error")
        return redirect(url_for("dashboard"))
    return send_file(
        file_path,
        as_attachment=True,
        download_name=submission["file_name"] or "submission",
    )


@app.route("/submissions/<int:submission_id>/review", methods=["POST"])
@login_required
@role_required("admin")
def review_submission(submission_id):
    """Mark an addressed submission as reviewed."""
    db = get_db()
    cursor = db.execute(
        """
        UPDATE submissions
        SET status = 'reviewed'
        WHERE id = ? AND admin_id = ?
        """,
        (submission_id, session["user_id"]),
    )
    db.commit()
    if cursor.rowcount == 0:
        flash("That submission was not found or is addressed to another admin.", "error")
    else:
        flash("Submission marked as reviewed.", "success")
    return redirect(url_for("admin_submissions"))


# ============================================================================
# Account administration and signup approval routes
# ============================================================================
# Administrators can create recipient login accounts, in addition to public registration.
@app.route("/admin/recipient-account", methods=["GET", "POST"])
@login_required
@role_required("admin")
def create_recipient_account():
    """Create a recipient account that belongs to the signed-in administrator."""
    form = RecipientAccountForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        recipient_name = form.recipient_name.data.strip()
        db = get_db()
        try:
            db.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, recipient_name, admin_id,
                    is_active
                )
                VALUES (?, ?, 'recipient', ?, ?, 0)
                """,
                (
                    username,
                    generate_password_hash(form.password.data),
                    recipient_name,
                    session["user_id"],
                ),
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            flash("That username is already in use.", "error")
        else:
            flash("Recipient account created.", "success")
            return redirect(url_for("create_recipient_account"))

    recipients = get_db().execute(
        """
        SELECT id, username, recipient_name, profile_picture, is_active
        FROM users
        WHERE role = 'recipient' AND admin_id = ? AND account_approved = 1
        ORDER BY is_active DESC, recipient_name COLLATE NOCASE, username
        """,
        (session["user_id"],),
    ).fetchall()
    return render_template(
        "recipient_account.html",
        form=form,
        recipient_accounts=recipients,
    )


@app.route(
    "/admin/recipient-account/<int:account_id>/promote",
    methods=["POST"],
)
@login_required
@role_required("admin")
@main_admin_required
def promote_recipient_account(account_id):
    """Promote one of this administrator's recipient accounts."""
    db = get_db()
    cursor = db.execute(
        """
        UPDATE users
        SET role = 'admin', admin_id = NULL
        WHERE id = ? AND role = 'recipient' AND admin_id = ?
            AND account_approved = 1
        """,
        (account_id, session["user_id"]),
    )
    db.commit()
    if cursor.rowcount == 0:
        flash(
            "That recipient account could not be found or is not managed by your account.",
            "error",
        )
    else:
        flash(
            "Recipient account promoted. They must sign in again for administrator access.",
            "success",
        )
    return redirect(url_for("create_recipient_account"))


@app.route("/admin/admin-account", methods=["GET", "POST"])
@login_required
@role_required("admin")
@main_admin_required
def create_admin_account():
    """Create an administrator account from the configured main account."""
    form = AdminAccountForm()
    db = get_db()
    if form.validate_on_submit():
        username = form.username.data.strip()
        try:
            db.execute(
                """
                INSERT INTO users (username, password_hash, role, recipient_name, admin_id)
                VALUES (?, ?, 'admin', '', NULL)
                """,
                (username, generate_password_hash(form.password.data)),
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            flash("That username is already in use.", "error")
        else:
            flash("Administrator account created.", "success")
            return redirect(url_for("create_admin_account"))

    managed_accounts = db.execute(
        """
        SELECT id, username, recipient_name, role, account_disabled
        FROM users
        WHERE account_approved = 1
        ORDER BY role, username COLLATE NOCASE
        """
    ).fetchall()
    return render_template(
        "admin_account.html",
        form=form,
        managed_accounts=managed_accounts,
    )


@app.route("/admin/accounts/<int:account_id>/toggle-access", methods=["POST"])
@login_required
@role_required("admin")
@main_admin_required
def toggle_account_access(account_id):
    """Disable or restore a login while retaining its account history."""
    if account_id == session["user_id"]:
        flash("You cannot disable your own main administrator account.", "error")
        return redirect(url_for("create_admin_account"))

    db = get_db()
    configured_admin = os.environ.get("ADMIN_USERNAME", "").strip()
    protected_admin = db.execute(
        "SELECT id FROM users WHERE username = ? AND role = 'admin'",
        (configured_admin,),
    ).fetchone()
    if protected_admin is not None and protected_admin["id"] == account_id:
        flash("The configured main administrator account cannot be disabled.", "error")
        return redirect(url_for("create_admin_account"))

    account = db.execute(
        """
        SELECT id, username, account_disabled
        FROM users
        WHERE id = ? AND account_approved = 1
        """,
        (account_id,),
    ).fetchone()
    if account is None:
        flash("That account was not found.", "error")
        return redirect(url_for("create_admin_account"))

    new_disabled_state = 0 if account["account_disabled"] else 1
    db.execute(
        "UPDATE users SET account_disabled = ? WHERE id = ?",
        (new_disabled_state, account_id),
    )
    db.commit()
    flash(
        "Account access disabled; its history was kept."
        if new_disabled_state
        else "Account access restored.",
        "success",
    )
    return redirect(url_for("create_admin_account"))


@app.route("/admin/signups")
@login_required
@role_required("admin")
def pending_signups():
    """Show public registrations awaiting approval to all administrators."""
    accounts = get_db().execute(
        """
        SELECT id, username, recipient_name
        FROM users
        WHERE role = 'recipient' AND account_approved = 0
        ORDER BY id
        """
    ).fetchall()
    return render_template("signup_approvals.html", accounts=accounts)


@app.route("/admin/signups/<int:account_id>/approve", methods=["POST"])
@login_required
@role_required("admin")
def approve_signup(account_id):
    """Approve a public registration and assign it to the reviewing admin."""
    db = get_db()
    cursor = db.execute(
        """
        UPDATE users
        SET account_approved = 1, is_active = 1, admin_id = ?
        WHERE id = ? AND role = 'recipient' AND account_approved = 0
        """,
        (session["user_id"], account_id),
    )
    db.commit()
    if cursor.rowcount == 0:
        flash("That pending signup was not found.", "error")
    else:
        flash("Account approved. The recipient can now sign in.", "success")
    return redirect(url_for("pending_signups"))


@app.route("/admin/signups/<int:account_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_signup(account_id):
    """Delete a public registration only while it is still pending."""
    db = get_db()
    account = db.execute(
        """
        SELECT id, profile_picture
        FROM users
        WHERE id = ? AND role = 'recipient' AND account_approved = 0
        """,
        (account_id,),
    ).fetchone()
    if account is None:
        flash("That pending signup was not found.", "error")
        return redirect(url_for("pending_signups"))

    try:
        db.execute(
            "DELETE FROM users WHERE id = ? AND role = 'recipient' AND account_approved = 0",
            (account_id,),
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        flash("That account could not be deleted because it has related records.", "error")
        return redirect(url_for("pending_signups"))

    if account["profile_picture"]:
        remove_profile_picture(account["profile_picture"])
    flash("Pending account deleted.", "success")
    return redirect(url_for("pending_signups"))


@app.route(
    "/admin/recipient-account/<int:account_id>/toggle-active",
    methods=["POST"],
)
@login_required
@role_required("admin")
def toggle_recipient_active(account_id):
    """Toggle profile visibility for one recipient managed by this admin."""
    db = get_db()
    cursor = db.execute(
        """
        UPDATE users
        SET is_active = 1 - is_active
        WHERE id = ? AND role = 'recipient' AND admin_id = ?
            AND account_approved = 1
        """,
        (account_id, session["user_id"]),
    )
    if cursor.rowcount == 0:
        db.commit()
        flash(
            "That recipient account could not be found or is not managed by your account.",
            "error",
        )
    else:
        account = db.execute(
            "SELECT is_active FROM users WHERE id = ?",
            (account_id,),
        ).fetchone()
        db.commit()
        if account["is_active"]:
            flash("Recipient profile activated and visible to you.", "success")
        else:
            flash("Recipient profile deactivated and hidden from you.", "success")
    return redirect(url_for("create_recipient_account"))


# Run this file directly, or use money_tracker/app.py as the project launcher.
if __name__ == "__main__":
    init_db()
    app.run()
