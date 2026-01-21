from flask import Flask, render_template, request, jsonify, url_for, make_response
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from datetime import datetime
import os
import secrets
import requests  # reverse geocoding
from flask import redirect
import smtplib
from email.message import EmailMessage


# Optional: load .env locally (safe on Heroku too)
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

app = Flask(__name__)
db = SQLAlchemy()

# -----------------------
# DB config (Heroku-safe)
# -----------------------
db_url = os.environ.get("DATABASE_URL")

# In production, DATABASE_URL must be set to Postgres. Never silently fall back to SQLite.
is_heroku = bool(os.environ.get("DYNO"))
allow_sqlite_fallback = os.environ.get("ALLOW_SQLITE_FALLBACK") == "1"

if not db_url:
    if is_heroku and not allow_sqlite_fallback:
        raise RuntimeError("DATABASE_URL is missing in production runtime")
    basedir = os.path.abspath(os.path.dirname(__file__))
    db_url = "sqlite:///" + os.path.join(basedir, "local.db")

# Heroku often uses postgres:// (SQLAlchemy expects postgresql:// or postgresql+psycopg2://)
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql+psycopg2://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db.init_app(app)

print(
    "DB configured:",
    "postgres" if app.config["SQLALCHEMY_DATABASE_URI"].startswith(
        "postgres") else app.config["SQLALCHEMY_DATABASE_URI"].split(":")[0],
)

# -----------------------
# Constants
# -----------------------
ALLOWED_RACES = ("Black", "Non-Black", "Prefer not to say")
DEVICE_COOKIE = "bd_device_id"
CHAIN_DOUBLECLICK_WINDOW_SECONDS = 5  # prevent accidental multi-create


# -----------------------
# Cookie helpers
# -----------------------


def is_https_request() -> bool:
    proto = request.headers.get("X-Forwarded-Proto", "http")
    return proto == "https"


def set_device_cookie(resp, device_id: str):
    resp.set_cookie(
        DEVICE_COOKIE,
        device_id,
        max_age=60 * 60 * 24 * 365,  # 1 year
        httponly=True,
        samesite="Lax",
        secure=is_https_request(),
    )
    return resp


def make_device_id():
    return secrets.token_urlsafe(18)


def get_or_set_device_id(resp=None):
    device_id = request.cookies.get(DEVICE_COOKIE)

    # optional header fallback
    if not device_id:
        device_id = request.headers.get("X-Device-Id")

    # optional body fallback
    if not device_id:
        data = request.get_json(silent=True) or {}
        device_id = data.get("device_id")

    if not device_id:
        device_id = make_device_id()

    if resp is not None:
        resp = set_device_cookie(resp, device_id)

    return device_id, resp

# -----------------------
# Models
# -----------------------


class Phase1Visit(db.Model):
    __tablename__ = "phase1_visits"
    id = db.Column(db.Integer, primary_key=True)
    device_id = db.Column(db.String(64), unique=True,
                          nullable=False, index=True)
    ip = db.Column(db.String(64), nullable=False, index=True)
    timestamp = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    lat = db.Column(db.Float, nullable=True)
    lon = db.Column(db.Float, nullable=True)
    city = db.Column(db.String(128), nullable=True)
    region = db.Column(db.String(128), nullable=True)
    country = db.Column(db.String(128), nullable=True)
    race = db.Column(db.String(32), nullable=False)


class Chain(db.Model):
    __tablename__ = "chains"
    id = db.Column(db.Integer, primary_key=True)
    chain_id = db.Column(db.String(16), unique=True,
                         nullable=False, index=True)
    started_at = db.Column(db.DateTime, nullable=True)
    creator_device_id = db.Column(db.String(64), nullable=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False,
                           default=datetime.utcnow)


class ChainStep(db.Model):
    __tablename__ = "chain_steps"
    id = db.Column(db.Integer, primary_key=True)
    chain_id = db.Column(db.String(16), nullable=False, index=True)
    step = db.Column(db.Integer, nullable=False, index=True)
    uuid = db.Column(db.String(64), nullable=False)

    device_id = db.Column(db.String(64), nullable=False, index=True)
    ip = db.Column(db.String(64), nullable=False, index=True)
    timestamp = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    lat = db.Column(db.Float, nullable=True)
    lon = db.Column(db.Float, nullable=True)
    city = db.Column(db.String(128), nullable=True)
    region = db.Column(db.String(128), nullable=True)
    country = db.Column(db.String(128), nullable=True)
    race = db.Column(db.String(32), nullable=False)

    __table_args__ = (
        db.UniqueConstraint("chain_id", "step", name="uq_chain_step"),
        db.UniqueConstraint("chain_id", "device_id",
                            name="uq_chain_device_once"),
    )


# Create tables
with app.app_context():
    db.create_all()
    print("db.create_all() completed")

# -----------------------
# Helpers
# -----------------------


def to_float(x):
    try:
        return float(x)
    except Exception:
        return None


def get_client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "unknown"


def make_chain_id():
    # 8 hex chars (≈4.3B combos)
    return secrets.token_hex(4).upper()


def get_recent_chain_for_device(device_id: str):
    """Return the most recently created chain for this device (or None)."""
    try:
        return (
            Chain.query.filter_by(creator_device_id=device_id)
            .order_by(Chain.created_at.desc())
            .first()
        )
    except Exception:
        return None


def is_recent(dt, seconds: int) -> bool:
    if not dt:
        return False
    try:
        return (datetime.utcnow() - dt).total_seconds() <= seconds
    except Exception:
        return False


def utc_iso(dt):
    return dt.isoformat() + "Z"


def reverse_geocode(lat, lon):
    if lat is None or lon is None:
        return None, None, None
    try:
        r = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"format": "jsonv2", "lat": lat,
                    "lon": lon, "zoom": 10, "addressdetails": 1},
            headers={
                "User-Agent": "BlackDollarSimulation/1.0 (contact: admin@blackdollar.net)"},
            timeout=5,
        )
        if r.status_code != 200:
            return None, None, None
        data = r.json() or {}
        addr = data.get("address", {}) or {}
        city = addr.get("city") or addr.get(
            "town") or addr.get("village") or addr.get("hamlet")
        region = addr.get("state") or addr.get("region")
        country = addr.get("country")
        return city, region, country
    except Exception:
        return None, None, None

# -----------------------
# Pages
# -----------------------


@app.route("/")
def index():
    resp = make_response(render_template("index.html"))
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    _, resp = get_or_set_device_id(resp)
    return resp


@app.route("/stats")
def stats():
    resp = make_response(render_template("stats.html"))
    _, resp = get_or_set_device_id(resp)
    return resp


@app.route("/dollar/<chain_id>/<int:step>")
def chain_step(chain_id, step):
    user_uuid = request.cookies.get("uuid")
    share_only = False
    share_url = None

    # Check if this chain exists
    latest = (
        db.session.query(ChainStep)
        .filter_by(chain_id=chain_id)
        .order_by(ChainStep.step.desc())
        .first()
    )

    if not latest:
        return render_template("chain_step.html", chain_id=chain_id, step=step, invalid_chain=True)

    # Determine the correct step number
    expected_step = latest.step + 1

    # Has this user/device already touched the chain?
    user_step = (
        db.session.query(ChainStep)
        .filter_by(chain_id=chain_id, uuid=user_uuid)
        .order_by(ChainStep.step.desc())
        .first()
    )

    if user_step:
        # Already participated → force to share-only mode
        share_only = True
        user_share_step = user_step.step + 1
        share_url = url_for("chain_step", chain_id=chain_id,
                            step=user_share_step)

        # Redirect to correct share step if they're on the wrong one
        if step != user_share_step:
            return redirect(share_url)

    else:
        # First time seeing this chain
        if step != expected_step:
            # Redirect to current valid step
            return redirect(url_for("chain_step", chain_id=chain_id, step=expected_step))

    return render_template(
        "chain_step.html",
        chain_id=chain_id,
        step=step,
        share_only=share_only,
        share_url=share_url,
        invalid_chain=False
    )


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/project")
def project():
    return render_template("project.html")


@app.route("/thanks")
def thanks():
    resp = make_response(render_template("thanks.html"))
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    _, resp = get_or_set_device_id(resp)
    return resp


@app.route("/chains")
def chains():
    resp = make_response(render_template("chains.html"))
    _, resp = get_or_set_device_id(resp)
    return resp


@app.route("/leaderboard")
def leaderboard():
    return render_template("leaderboard.html")


@app.route("/dollar/new")
@app.route("/dollar/new/")
def dollar_new_root():
    return redirect(url_for("dollar_step", chain_id="new", step=1))


@app.route("/dollar/<chain_id>")
@app.route("/dollar/<chain_id>/")
def dollar_chain_root(chain_id):
    # Always redirect to step 1
    return redirect(url_for("dollar_step", chain_id=chain_id, step=1))


# -----------------------
# Phase 1 API
# -----------------------


@app.route("/api/track", methods=["POST"])
def track():
    data = request.get_json(silent=True) or {}
    race = data.get("race")
    device_id, _ = get_or_set_device_id(None)

    def reply(payload, status=200):
        resp = make_response(jsonify(payload), status)
        return set_device_cookie(resp, device_id)

    if race not in ALLOWED_RACES:
        return reply({"status": "error", "message": "Invalid identity choice."}, 400)

    ip = get_client_ip()
    lat = to_float(data.get("lat"))
    lon = to_float(data.get("lon"))

    city = data.get("city")
    region = data.get("region")
    country = data.get("country")
    if not city and not region and not country:
        city2, region2, country2 = reverse_geocode(lat, lon)
        city = city2 or city
        region = region2 or region
        country = country2 or country

    v = Phase1Visit(
        device_id=device_id,
        ip=ip,
        race=race,
        lat=lat,
        lon=lon,
        city=city,
        region=region,
        country=country,
        timestamp=datetime.utcnow(),
    )

    try:
        db.session.add(v)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return reply({"status": "error", "message": "Already recorded from this device."}, 409)

    return reply({"status": "ok"}, 200)


@app.route("/start")
def start():
    """Create a new chain and redirect to step 1 (single canonical entry-point)."""
    device_id, _ = get_or_set_device_id(None)

    # Prevent accidental double-creates from double-click / slow networks
    recent = get_recent_chain_for_device(device_id)
    if recent and is_recent(recent.created_at, CHAIN_DOUBLECLICK_WINDOW_SECONDS):
        return redirect(url_for("dollar_step", chain_id=recent.chain_id, step=1))

    for _ in range(10):
        chain_id = make_chain_id()
        c = Chain(
            chain_id=chain_id,
            creator_device_id=device_id,
            created_at=datetime.utcnow(),
            started_at=datetime.utcnow(),
        )
        try:
            db.session.add(c)
            db.session.commit()
            return redirect(url_for("dollar_step", chain_id=chain_id, step=1))
        except IntegrityError:
            db.session.rollback()
            continue

    return "Could not create chain. Try again.", 500


@app.route("/chain/new")
def chain_new():
    # Legacy alias (kept for old links)
    return redirect(url_for("start"))


@app.route("/api/hits")
def hits():
    """Participant counter endpoint.

    Phase 1 used a geovisits table. The chain system is now a chain-of-custody
    ledger, so the most truthful "participants" number is how many steps have
    actually been recorded.
    """
    try:
        total_steps = ChainStep.query.count()
        unique_participants = (
            db.session.query(func.count(func.distinct(
                ChainStep.device_id))).scalar() or 0
        )
        total_chains = Chain.query.count()
    except Exception:
        # If DB isn't ready yet, fail soft.
        total_steps = 0
        unique_participants = 0
        total_chains = 0

    return jsonify(
        {
            "count": int(total_steps),  # backward compatible field name
            "total_steps": int(total_steps),
            "unique_participants": int(unique_participants),
            "total_chains": int(total_chains),
        }
    )


@app.route("/api/device/status")
def device_status():
    """Lightweight device gate for UI: detect if this device has an open chain it created."""
    device_id, _ = get_or_set_device_id(None)

    def reply(payload, status=200):
        resp = make_response(jsonify(payload), status)
        return set_device_cookie(resp, device_id)

    try:
        # "Open chain" = created by this device AND has no steps yet
        # We pick the most recent such chain.
        q = (
            db.session.query(Chain)
            .outerjoin(ChainStep, ChainStep.chain_id == Chain.chain_id)
            .filter(Chain.creator_device_id == device_id)
            .group_by(Chain.id)
            .having(func.coalesce(func.count(ChainStep.id), 0) == 0)
            .order_by(Chain.created_at.desc())
        )
        open_chain = q.first()
    except Exception:
        open_chain = None

    if not open_chain:
        return reply({"status": "ok", "has_open_chain": False}, 200)

    first_url = url_for("dollar_step", chain_id=open_chain.chain_id, step=1)
    return reply(
        {
            "status": "ok",
            "has_open_chain": True,
            "chain_id": open_chain.chain_id,
            "first_url": first_url,
            "message": "You already started a chain. Share your link to someone else to keep it moving.",
        },
        200,
    )


# -----------------------
# Phase 2 API (Chain)
# -----------------------


# -----------------------
# Phase 2 API (Chain)
# -----------------------


@app.route("/api/chain/start", methods=["POST"])
def chain_start():
    device_id, _ = get_or_set_device_id(None)

    def reply(payload, status=200):
        resp = make_response(jsonify(payload), status)
        return set_device_cookie(resp, device_id)

    # Prevent accidental double-creates from double-click / slow networks
    recent = get_recent_chain_for_device(device_id)
    if recent and is_recent(recent.created_at, CHAIN_DOUBLECLICK_WINDOW_SECONDS):
        first_url = url_for("dollar_step", chain_id=recent.chain_id, step=1)
        return reply(
            {"status": "ok", "chain_id": recent.chain_id,
                "url": first_url, "reused": True},
            200,
        )

    ip = get_client_ip()

    for _ in range(10):
        chain_id = make_chain_id()
        c = Chain(
            chain_id=chain_id,
            creator_device_id=device_id,
            created_at=datetime.utcnow(),
            started_at=datetime.utcnow(),
        )

        try:
            db.session.add(c)
            db.session.commit()

            # IMPORTANT: Do NOT write a "step 0" row under the creator's device_id.
            # It would block the creator from recording step 1 due to uq_chain_device_once.

            first_url = url_for("dollar_step", chain_id=chain_id, step=1)
            return reply({"status": "ok", "chain_id": chain_id, "url": first_url}, 200)

        except IntegrityError:
            db.session.rollback()
            continue

    return reply({"status": "error", "message": "Could not create chain. Please try again."}, 500)


@app.route("/api/chain/track", methods=["POST"])
def chain_track():
    data = request.get_json(silent=True) or {}
    chain_id = data.get("chain_id")
    step = data.get("step")
    race = data.get("race")

    device_id, _ = get_or_set_device_id(None)

    def reply(payload, status=200):
        resp = make_response(jsonify(payload), status)
        return set_device_cookie(resp, device_id)

    if not chain_id:
        return reply({"status": "error", "message": "Missing chain_id."}, 400)

    try:
        step = int(step)
        if step < 1:
            raise ValueError
    except Exception:
        return reply({"status": "error", "message": "Invalid step."}, 400)

    if race not in ALLOWED_RACES:
        return reply({"status": "error", "message": "Invalid identity choice."}, 400)

    ip = get_client_ip()

    # "new" chain: create the chain only when the participant clicks Record.
    # This keeps refreshes from creating extra chains and matches the "consent-first" flow.
    if chain_id == "new":
        # prevent accidental multi-creates from double click / slow networks
        recent = get_recent_chain_for_device(device_id)
        if recent and is_recent(recent.created_at, CHAIN_DOUBLECLICK_WINDOW_SECONDS):
            chain_id = recent.chain_id
        else:
            for _ in range(10):
                new_id = make_chain_id()
                c = Chain(
                    chain_id=new_id,
                    creator_device_id=device_id,
                    created_at=datetime.utcnow(),
                    started_at=datetime.utcnow(),
                )
                try:
                    db.session.add(c)
                    db.session.commit()
                    chain_id = new_id
                    break
                except IntegrityError:
                    db.session.rollback()
                    continue
            if chain_id == "new":
                return reply({"status": "error", "message": "Could not create chain. Please try again."}, 500)

    chain_exists = Chain.query.filter_by(chain_id=chain_id).first()
    if not chain_exists:
        return reply({"status": "error", "message": "Unknown chain_id."}, 400)

    max_step = db.session.query(func.max(ChainStep.step)).filter_by(
        chain_id=chain_id).scalar()
    max_step = int(max_step or 0)
    expected = max_step + 1

    if step != expected:
        expected_url = url_for("dollar_step", chain_id=chain_id, step=expected)
        return reply(
            {
                "status": "error",
                "code": "CHAIN_MOVED_FORWARD",
                "message": "Someone already recorded this step. Use the newest link below.",
                "expected_step": expected,
                "expected_url": expected_url,
            },
            409,
        )

    lat = to_float(data.get("lat"))
    lon = to_float(data.get("lon"))

    city = data.get("city")
    region = data.get("region")
    country = data.get("country")
    if not city and not region and not country:
        city2, region2, country2 = reverse_geocode(lat, lon)
        city = city2 or city
        region = region2 or region
        country = country2 or country

    row = ChainStep(
        chain_id=chain_id,
        step=step,
        device_id=device_id,
        ip=ip,
        race=race,
        lat=lat,
        lon=lon,
        city=city,
        region=region,
        country=country,
        timestamp=datetime.utcnow(),
    )

    try:
        db.session.add(row)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()

        max_step_now = db.session.query(
            func.max(ChainStep.step)).filter_by(chain_id=chain_id).scalar()
        max_step_now = int(max_step_now or 0)
        expected_now = max_step_now + 1
        expected_url_now = url_for(
            "dollar_step", chain_id=chain_id, step=expected_now)

        already = ChainStep.query.filter_by(
            chain_id=chain_id, device_id=device_id).first()
        if already:
            return reply(
                {
                    "status": "error",
                    "code": "ALREADY_PARTICIPATED",
                    "message": "You already participated in this chain (one step per chain). You can participate again when you receive a different chain.",
                    "your_step": int(already.step),
                    "expected_step": expected_now,
                    "expected_url": expected_url_now,
                },
                409,
            )

        return reply(
            {
                "status": "error",
                "code": "STEP_TAKEN",
                "message": "Someone already recorded this step. Use the newest link below.",
                "expected_step": expected_now,
                "expected_url": expected_url_now,
            },
            409,
        )

    next_step = step + 1
    next_url = url_for("chain_step", chain_id=chain_id, step=next_step)
    return reply({"status": "ok", "chain_id": chain_id, "next_step": next_step, "next_url": next_url}, 200)

# -----------------------
# Chain Explorer API
# -----------------------


@app.route("/api/chain/summary")
def chain_summary():
    q = (
        db.session.query(
            Chain.chain_id.label("chain_id"),
            Chain.created_at.label("created_at"),
            func.coalesce(func.max(ChainStep.step), 0).label("max_step"),
            func.coalesce(func.count(ChainStep.id), 0).label("count_rows"),
            func.min(ChainStep.timestamp).label("first_step_ts"),
            func.max(ChainStep.timestamp).label("last_step_ts"),
        )
        .outerjoin(ChainStep, ChainStep.chain_id == Chain.chain_id)
        .group_by(Chain.chain_id, Chain.created_at)
    )

    rows = q.all()
    chains = []
    longest = 0
    total_steps_logged = ChainStep.query.count()

    for r in rows:
        length = int(r.max_step or 0)
        longest = max(longest, length)
        first_ts = r.first_step_ts or r.created_at
        last_ts = r.last_step_ts or r.created_at
        chains.append(
            {
                "chain_id": r.chain_id,
                "length": length,
                "first_ts": utc_iso(first_ts),
                "last_ts": utc_iso(last_ts),
                "count_rows": int(r.count_rows or 0),
                "started_at": utc_iso(r.created_at),
            }
        )

    chains.sort(key=lambda c: (c["length"], c["last_ts"]), reverse=True)

    return jsonify(
        {
            "status": "ok",
            "total_chains": len(chains),
            "total_steps_logged": total_steps_logged,
            "longest_chain": longest,
            "chains": chains,
        }
    )


@app.route("/api/chain/<chain_id>")
def chain_detail(chain_id):
    rows = (
        ChainStep.query.filter_by(chain_id=chain_id)
        .order_by(ChainStep.step.asc(), ChainStep.timestamp.asc())
        .all()
    )
    out = []
    for r in rows:
        out.append(
            {
                "chain_id": r.chain_id,
                "step": int(r.step),
                "timestamp": utc_iso(r.timestamp),
                "race": r.race,
                "lat": r.lat,
                "lon": r.lon,
                "city": r.city,
                "region": r.region,
                "country": r.country,
            }
        )
    return jsonify({"status": "ok", "chain_id": chain_id, "steps": out})


def send_contact_via_mailertogo(name, email, subject, message):
    host = os.environ["MAILERTOGO_SMTP_HOST"]
    port = int(os.environ["MAILERTOGO_SMTP_PORT"])
    user = os.environ["MAILERTOGO_SMTP_USER"]
    password = os.environ["MAILERTOGO_SMTP_PASSWORD"]

    to_email = os.environ.get("CONTACT_TO_EMAIL", "info@collaborativeecon.com")
    from_email = os.environ.get(
        "CONTACT_FROM_EMAIL", "no-reply@blackdollar.net")

    msg = EmailMessage()
    msg["From"] = f"Collaborative Economics <{from_email}>"
    msg["To"] = to_email
    msg["Subject"] = subject or "New contact form message"
    msg["Reply-To"] = email

    body = f"""
New contact form message:

Name: {name}
Email: {email}

Message:
{message}
"""
    msg.set_content(body)

    with smtplib.SMTP(host, port, timeout=20) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)


@app.route("/contact", methods=["GET", "POST"])
def contact():
    form = {}

    if request.method == "POST":
        form = request.form.to_dict(flat=True)

        name = (form.get("name") or "").strip()
        email = (form.get("email") or "").strip()
        subject = (form.get("subject") or "").strip()
        message = (form.get("message") or "").strip()
        consent = form.get("consent") == "on"

        if not (name and email and message):
            return render_template(
                "contact.html",
                error="Please complete all required fields.",
                form=form,
            )

        if not consent:
            return render_template(
                "contact.html",
                error="Consent is required to submit this message.",
                form=form,
            )

        try:
            send_contact_via_mailertogo(name, email, subject, message)
            return render_template("contact.html", success=True, form={})
        except Exception as e:
            print("MailerToGo error:", repr(e))
            return render_template(
                "contact.html",
                error="Could not send message right now. Please try again.",
                form=form,
            )

    return render_template("contact.html", form=form)

# -----------------------
# Reset
# -----------------------


@app.route("/api/reset", methods=["POST"])
def reset():
    try:
        db.session.query(ChainStep).delete(synchronize_session=False)
        db.session.query(Chain).delete(synchronize_session=False)
        db.session.query(Phase1Visit).delete(synchronize_session=False)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": f"Reset failed: {str(e)}"}), 500

    resp = make_response(
        jsonify({"status": "ok", "message": "All data + device identity cleared"}), 200)
    resp.delete_cookie(DEVICE_COOKIE, path="/")
    resp.set_cookie(
        DEVICE_COOKIE,
        "",
        expires=0,
        max_age=0,
        path="/",
        httponly=True,
        samesite="Lax",
        secure=is_https_request(),
    )
    return resp


if __name__ == "__main__":
    # In production Heroku uses gunicorn; this is for local dev only.
    app.run(host="0.0.0.0", port=5000, debug=True)
