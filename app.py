from sqlalchemy import text, inspect, desc, func, select
from sqlalchemy.exc import IntegrityError
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from flask import Flask, render_template, request, jsonify, url_for, make_response, redirect
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timedelta
from uuid import uuid4
from contextlib import contextmanager
import os
import secrets
import requests
import smtplib
from email.message import EmailMessage
from flask_cors import CORS

# Optional: load .env locally (safe on Heroku too)
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

app = Flask(__name__)
CORS(app)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or os.environ.get(
    "FLASK_SECRET_KEY") or "dev-secret-change-me"
db = SQLAlchemy()
serializer = URLSafeTimedSerializer(
    app.config["SECRET_KEY"], salt="bd-continue")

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
ALLOWED_RACES = ("Black", "Non-Black")
DEVICE_COOKIE = "bd_device_id"
CHAIN_DOUBLECLICK_WINDOW_SECONDS = 5  # prevent accidental multi-create
ALLOWED_CATEGORIES = (
    "Consumer Finance & Banking",
    "Small Business & Agriculture",
    "Education Equity & Mentorship Centers",
    "Health Care Facilities & Services",
    "Community Safety",
    "Second Chance Re-entry Programs",
    "Children Facilities",
    "Political Empowerment",
    "Applied Technology & Trades Training Centers",
    "Grocery Stores",
    "Fatherhood Advocacy",

)


# -----------------------
# Helper Classes
# -----------------------
class CookieManager:
    @staticmethod
    def is_https_request() -> bool:
        proto = request.headers.get("X-Forwarded-Proto", "http")
        return proto == "https"

    @staticmethod
    def set_device_cookie(resp, device_id: str):
        resp.set_cookie(
            DEVICE_COOKIE,
            device_id,
            max_age=60 * 60 * 24 * 365,
            httponly=True,
            samesite="Lax",
            secure=CookieManager.is_https_request(),
        )
        return resp

    @staticmethod
    def get_or_set_device_id(resp=None):
        device_id = request.cookies.get(DEVICE_COOKIE)

        # Check headers
        if not device_id:
            device_id = request.headers.get("X-Device-Id")

        # Check JSON body
        if not device_id:
            data = request.get_json(silent=True) or {}
            device_id = data.get("device_id")

        # Generate new if not found
        if not device_id:
            device_id = secrets.token_urlsafe(18)

        # Set cookie if response object provided
        if resp is not None:
            resp = CookieManager.set_device_cookie(resp, device_id)

        return device_id, resp

    @staticmethod
    def clear_device_cookie(resp):
        resp.delete_cookie(DEVICE_COOKIE, path="/")
        resp.set_cookie(
            DEVICE_COOKIE,
            "",
            expires=0,
            max_age=0,
            path="/",
            httponly=True,
            samesite="Lax",
            secure=CookieManager.is_https_request(),
        )
        return resp


class LocationService:
    _cache = {}

    @staticmethod
    def get_location_data(lat=None, lon=None, city=None, region=None, country=None):
        """Get location data with reverse geocoding if needed."""
        # If we already have location info, return it
        if city or region or country:
            return city, region, country

        # If we have coordinates, try reverse geocoding
        if lat is not None and lon is not None:
            return LocationService.reverse_geocode(lat, lon)

        return None, None, None

    @staticmethod
    def reverse_geocode(lat, lon):
        """Enhanced reverse geocoding with caching."""
        if lat is None or lon is None:
            return None, None, None

        # Simple cache key
        cache_key = f"{lat:.4f},{lon:.4f}"

        # Check cache
        if cache_key in LocationService._cache:
            return LocationService._cache[cache_key]

        try:
            # Use a more reliable geocoding service with fallback
            r = requests.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={
                    "format": "jsonv2",
                    "lat": lat,
                    "lon": lon,
                    "zoom": 10,
                    "addressdetails": 1,
                    "namedetails": 0,
                    "extratags": 0
                },
                headers={
                    "User-Agent": "BlackDollarSimulation/1.0 (contact: admin@blackdollar.net)",
                    "Accept-Language": "en"
                },
                timeout=10,
            )

            if r.status_code == 200:
                data = r.json() or {}
                addr = data.get("address", {}) or {}

                # Extract city/town/village
                city = (addr.get("city") or addr.get("town") or
                        addr.get("village") or addr.get("hamlet") or
                        addr.get("municipality"))

                # Extract region/state
                region = addr.get("state") or addr.get(
                    "region") or addr.get("county")

                # Extract country
                country = addr.get("country")

                result = (city, region, country)

                # Cache the result
                LocationService._cache[cache_key] = result

                return result
            else:
                print(f"Reverse geocoding failed with status {r.status_code}")
                return None, None, None
        except Exception as e:
            print(f"Reverse geocoding error: {e}")
            return None, None, None


# -----------------------
# Convenience Functions
# -----------------------
def is_https_request() -> bool:
    return CookieManager.is_https_request()


def set_device_cookie(resp, device_id: str):
    return CookieManager.set_device_cookie(resp, device_id)


def get_or_set_device_id(resp=None):
    return CookieManager.get_or_set_device_id(resp)


def to_float(x):
    try:
        return float(x)
    except Exception:
        return None


def get_client_ip():
    import ipaddress
    # Heroku appends its observed connecting peer to the right of XFF.
    # Outside that routing boundary, do not trust forwarded headers.
    if os.environ.get("DYNO"):
        forwarded = request.headers.get("X-Forwarded-For", "")
        candidate = forwarded.rsplit(",", 1)[-1].strip()
    else:
        candidate = request.remote_addr or ""
    try:
        address = ipaddress.ip_address(candidate)
        if "%" in candidate:
            return "unknown"
        return str(address)
    except ValueError:
        return "unknown"


def sign_continue_token(chain_id: str, step: int, device_id: str) -> str:
    return serializer.dumps({"chain_id": chain_id, "step": step, "device_id": device_id})


def verify_continue_token(token: str, max_age: int = 300) -> dict:
    return serializer.loads(token, max_age=max_age)


def make_chain_id():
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


def participation_location(ip):
    import ipaddress, math
    try:
        if ipaddress.ip_address(ip).is_global:
            response = requests.get(f"https://ipapi.co/{ip}/json/", timeout=2, allow_redirects=False)
            if response.status_code == 200:
                data = response.json()
                lat, lon = float(data["latitude"]), float(data["longitude"])
                if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
                    return lat, lon, data.get("city"), data.get("region"), data.get("country_name"), "success"
    except (ValueError, TypeError, KeyError, requests.RequestException):
        pass
    return 0.0, 0.0, None, None, None, "failed"


def get_location_from_ip(ip_address):
    """Get approximate location from IP address."""
    try:
        # Skip localhost and private IPs
        if ip_address in ["127.0.0.1", "localhost", "::1"] or ip_address.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.", "172.19.", "172.20.", "172.21.", "172.22.", "172.23.", "172.24.", "172.25.", "172.26.", "172.27.", "172.28.", "172.29.", "172.30.", "172.31.")):
            return None, None, None, None, None

        # Try ipapi.co (free tier: 1000 requests/month)
        response = requests.get(
            f"https://ipapi.co/{ip_address}/json/", timeout=3)
        if response.status_code == 200:
            data = response.json()
            lat = to_float(data.get("latitude"))
            lon = to_float(data.get("longitude"))
            city = data.get("city")
            region = data.get("region")
            country = data.get("country_name")

            if lat is not None and lon is not None:
                return lat, lon, city, region, country

        # Fallback: ipinfo.io (free tier: 50,000 requests/month)
        response = requests.get(
            f"https://ipinfo.io/{ip_address}/json", timeout=3)
        if response.status_code == 200:
            data = response.json()
            loc = data.get("loc", "").split(",")
            if len(loc) == 2:
                lat = to_float(loc[0])
                lon = to_float(loc[1])
                city = data.get("city")
                region = data.get("region")
                country = data.get("country")

                if lat is not None and lon is not None:
                    return lat, lon, city, region, country

    except Exception as e:
        print(f"IP geolocation error for {ip_address}: {e}")

    return None, None, None, None, None


def get_city_coordinates(city_name, country_name=None):
    """Get approximate coordinates for a city name."""
    if not city_name:
        return None

    cache_key = f"{city_name}_{country_name}"
    if cache_key in LocationService._cache:
        return LocationService._cache[cache_key]

    try:
        # Try to geocode the city
        query = city_name
        if country_name:
            query += f", {country_name}"

        r = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={
                "q": query,
                "format": "jsonv2",
                "limit": 1,
                "addressdetails": 0
            },
            headers={
                "User-Agent": "BlackDollarSimulation/1.0 (contact: admin@blackdollar.net)",
                "Accept-Language": "en"
            },
            timeout=5,
        )

        if r.status_code == 200:
            data = r.json()
            if data and len(data) > 0:
                lat = to_float(data[0].get("lat"))
                lon = to_float(data[0].get("lon"))
                if lat is not None and lon is not None:
                    result = (lat, lon)
                    LocationService._cache[cache_key] = result
                    return result
    except Exception as e:
        print(f"City geocoding error for {city_name}: {e}")

    return None


# -----------------------
# Models
# -----------------------
class Phase1Visit(db.Model):
    __tablename__ = "phase1_visits"
    id = db.Column(db.Integer, primary_key=True)
    device_id = db.Column(db.String(255), unique=True,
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
    creator_device_id = db.Column(db.String(255), nullable=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False,
                           default=datetime.utcnow)


class ChainStep(db.Model):
    __tablename__ = "chain_steps"
    id = db.Column(db.Integer, primary_key=True)
    chain_id = db.Column(db.String(16), nullable=False, index=True)
    step = db.Column(db.Integer, nullable=False, index=True)
    uuid = db.Column(db.String(255), nullable=False)

    device_id = db.Column(db.String(255), nullable=False, index=True)
    ip = db.Column(db.String(64), nullable=False, index=True)
    timestamp = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    lat = db.Column(db.Float, nullable=True)
    lon = db.Column(db.Float, nullable=True)
    city = db.Column(db.String(128), nullable=True)
    region = db.Column(db.String(128), nullable=True)
    country = db.Column(db.String(128), nullable=True)
    race = db.Column(db.String(32), nullable=False)
    category = db.Column(db.String(100), nullable=True, index=True)
    incident_ticket = db.Column(db.String(32))
    data_quality_status = db.Column(db.String(32))
    record_source = db.Column(db.String(32))
    reviewed_at = db.Column(db.DateTime)
    consent_at = db.Column(db.DateTime)
    consent_version = db.Column(db.String(32))
    geo_source = db.Column(db.String(32))
    geo_lookup_status = db.Column(db.String(32))
    app_version = db.Column(db.String(64))
    campaign_id = db.Column(db.String(64))
    referral_source = db.Column(db.String(64))

    __table_args__ = (
        db.UniqueConstraint("chain_id", "step", name="uq_chain_step"),
        db.UniqueConstraint("chain_id", "device_id",
                            name="uq_chain_device_once"),
    )


class ResearchIncident(db.Model):
    __tablename__ = "research_incidents"
    ticket = db.Column(db.String(32), primary_key=True)
    discovered_on = db.Column(db.Date, nullable=False)
    description = db.Column(db.Text, nullable=False)

# Schema upgrades are additive and must succeed before serving requests.
with app.app_context():
    db.create_all()
    with db.engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("ALTER TABLE chain_steps ADD COLUMN IF NOT EXISTS category VARCHAR(100)"))
        elif "category" not in {c["name"] for c in inspect(conn).get_columns("chain_steps")}:
            conn.execute(text("ALTER TABLE chain_steps ADD COLUMN category VARCHAR(100)"))
        columns = {c["name"] for c in inspect(conn).get_columns("chain_steps")}
        for name, kind in {
            "incident_ticket": "VARCHAR(32)", "data_quality_status": "VARCHAR(32)",
            "record_source": "VARCHAR(32)", "reviewed_at": "TIMESTAMP",
            "consent_at": "TIMESTAMP", "consent_version": "VARCHAR(32)",
            "geo_source": "VARCHAR(32)", "geo_lookup_status": "VARCHAR(32)",
            "app_version": "VARCHAR(64)", "campaign_id": "VARCHAR(64)",
            "referral_source": "VARCHAR(64)"
        }.items():
            if name not in columns:
                guard = "IF NOT EXISTS " if conn.dialect.name == "postgresql" else ""
                conn.execute(text(f"ALTER TABLE chain_steps ADD COLUMN {guard}{name} {kind}"))
        conn.execute(text("INSERT INTO research_incidents (ticket, discovered_on, description) VALUES (:ticket, :day, :description) ON CONFLICT (ticket) DO NOTHING"),
                     {"ticket": "Tckt12132026", "day": "2026-12-13", "description": "Legacy premature participation and default category/identity; classification is suspected, not proof."})
        conn.execute(text("""UPDATE chain_steps SET record_source='legacy',
            data_quality_status=CASE WHEN race='Prefer not to say' AND category='Consumer Finance & Banking' AND lat IS NULL AND lon IS NULL AND step=1 THEN 'suspected_automatic' ELSE 'legacy_unverified' END,
            incident_ticket=CASE WHEN race='Prefer not to say' AND category='Consumer Finance & Banking' AND lat IS NULL AND lon IS NULL AND step=1 THEN 'Tckt12132026' ELSE NULL END,
            reviewed_at=CURRENT_TIMESTAMP,
            geo_lookup_status=CASE WHEN lat IS NULL OR lon IS NULL OR (lat=0 AND lon=0) THEN 'legacy_missing' ELSE 'legacy_unverified' END
            WHERE record_source IS NULL"""))
        for ddl in (
            "CREATE INDEX IF NOT EXISTS chain_steps_timestamp_idx ON chain_steps (timestamp DESC)",
            "CREATE INDEX IF NOT EXISTS phase1_visits_timestamp_idx ON phase1_visits (timestamp DESC)",
            "CREATE INDEX IF NOT EXISTS chain_steps_chain_step_idx ON chain_steps (chain_id, step)",
            "CREATE INDEX IF NOT EXISTS ix_chain_steps_category ON chain_steps (category)",
        ):
            conn.execute(text(ddl))


# -----------------------
# Context Manager
# -----------------------
@contextmanager
def transaction_with_retry(max_retries=3):
    """Context manager for database transactions with retry logic."""
    for attempt in range(max_retries):
        try:
            yield
            db.session.commit()
            return
        except IntegrityError as e:
            db.session.rollback()
            if attempt == max_retries - 1:
                raise e
            import time
            time.sleep(0.1 * (attempt + 1))  # Exponential backoff
        except Exception as e:
            db.session.rollback()
            raise e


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


@app.route("/dollar/<chain_id>", defaults={"step": 1})
@app.route("/dollar/<chain_id>/", defaults={"step": 1})
@app.route("/dollar/<chain_id>/<int:step>")
@app.route("/dollar/<chain_id>/<int:step>/")
def chain_step(chain_id, step=1):
    # Remove trailing slash if present
    if chain_id.endswith('/'):
        chain_id = chain_id.rstrip('/')

    device_id, resp = get_or_set_device_id(None)
    from flask import after_this_request
    @after_this_request
    def persist_device(response):
        return set_device_cookie(response, device_id)

    # Check if user has already participated in this chain
    participated = (
        db.session.query(ChainStep)
        .filter_by(chain_id=chain_id, device_id=device_id)
        .first()
    )

    # Get user's category if they participated
    user_category = None
    if participated:
        user_category = participated.category

    # Special: "new" is the entry point before a real chain_id exists.
    if chain_id == "new":
        return render_template(
            "chain_step.html",
            chain_id="new",
            step=step,
            share_only=False,
            share_url="",
            invalid_chain=False,
            expected_step=1,
            already_participated=False,
            user_category=user_category,
            categories=ALLOWED_CATEGORIES
        )

    # Check if this chain exists
    latest = (
        db.session.query(ChainStep)
        .filter_by(chain_id=chain_id)
        .order_by(ChainStep.step.desc())
        .first()
    )

    if not latest and not Chain.query.filter_by(chain_id=chain_id).first():
        return render_template(
            "chain_step.html",
            chain_id=chain_id,
            step=step,
            share_only=False,
            share_url="",
            invalid_chain=True,
            expected_step=1,
            already_participated=False,
            user_category=user_category,
            categories=ALLOWED_CATEGORIES
        )

    expected_step = latest.step + 1 if latest else 1
    share_only = False
    share_url = ""

    if participated:
        # User has already participated
        share_only = True
        share_url = url_for("chain_step", chain_id=chain_id,
                            step=participated.step + 1)

    return render_template(
        "chain_step.html",
        chain_id=chain_id,
        step=step,
        share_only=share_only,
        share_url=share_url,
        invalid_chain=False,
        expected_step=expected_step,
        already_participated=bool(participated),
        user_category=user_category,
        categories=ALLOWED_CATEGORIES,
        user_step=participated.step if participated else None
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
    resp = make_response(render_template("chains.html", categories=ALLOWED_CATEGORIES))
    _, resp = get_or_set_device_id(resp)
    return resp


@app.route("/leaderboard")
def leaderboard():
    return render_template("leaderboard.html")


# -----------------------
# Debug & Test Endpoints
# -----------------------
@app.route("/debug/geo")
def debug_geo():
    if not research_export_authorized():
        return jsonify(status="error", message="Unauthorized"), 401
    """Debug endpoint to check geolocation data."""
    try:
        # Count steps with and without location
        total_steps = ChainStep.query.count()
        steps_with_coords = ChainStep.query.filter(
            ChainStep.lat.isnot(None),
            ChainStep.lon.isnot(None),
            ((ChainStep.lat != 0) | (ChainStep.lon != 0)),
            ChainStep.geo_lookup_status != "failed"
        ).count()

        steps_with_city = ChainStep.query.filter(
            ChainStep.city.isnot(None),
            ChainStep.city != ''
        ).count()

        # Get sample data
        sample_steps = ChainStep.query.filter(
            ChainStep.lat.isnot(None),
            ChainStep.lon.isnot(None)
        ).limit(5).all()

        html = f"""
        <h1>Geolocation Debug</h1>
        <p>Total steps: {total_steps}</p>
        <p>Steps with coordinates: {steps_with_coords}</p>
        <p>Steps with city data: {steps_with_city}</p>

        <h2>Sample steps with location:</h2>
        <table border="1">
            <tr>
                <th>Chain ID</th>
                <th>Step</th>
                <th>Lat</th>
                <th>Lon</th>
                <th>City</th>
                <th>Region</th>
                <th>Country</th>
            </tr>
        """

        for step in sample_steps:
            html += f"""
            <tr>
                <td>{step.chain_id}</td>
                <td>{step.step}</td>
                <td>{step.lat}</td>
                <td>{step.lon}</td>
                <td>{step.city or 'None'}</td>
                <td>{step.region or 'None'}</td>
                <td>{step.country or 'None'}</td>
            </tr>
            """

        html += "</table>"

        # Also check Phase1 visits
        total_visits = Phase1Visit.query.count()
        visits_with_coords = Phase1Visit.query.filter(
            Phase1Visit.lat.isnot(None),
            Phase1Visit.lon.isnot(None)
        ).count()

        html += f"""
        <h2>Phase1 Visits:</h2>
        <p>Total visits: {total_visits}</p>
        <p>Visits with coordinates: {visits_with_coords}</p>
        """

        return html

    except Exception as e:
        return f"<h1>Error:</h1><p>{e}</p>"


@app.route("/test/create-sample-geo", methods=["GET"])
def create_sample_geo():
    if os.environ.get("ENABLE_LOCAL_SAMPLE_DATA") != "1" or db.engine.dialect.name != "sqlite":
        return jsonify(status="error", message="Sample data disabled"), 403
    """Create sample chain steps with geolocation data for testing."""
    try:
        # Sample cities with coordinates
        sample_locations = [
            {"city": "New York", "region": "NY", "country": "USA",
                "lat": 40.7128, "lon": -74.0060},
            {"city": "Los Angeles", "region": "CA",
                "country": "USA", "lat": 34.0522, "lon": -118.2437},
            {"city": "Chicago", "region": "IL", "country": "USA",
                "lat": 41.8781, "lon": -87.6298},
            {"city": "Houston", "region": "TX", "country": "USA",
                "lat": 29.7604, "lon": -95.3698},
            {"city": "Miami", "region": "FL", "country": "USA",
                "lat": 25.7617, "lon": -80.1918},
            {"city": "Atlanta", "region": "GA", "country": "USA",
                "lat": 33.7490, "lon": -84.3880},
            {"city": "Detroit", "region": "MI", "country": "USA",
                "lat": 42.3314, "lon": -83.0458},
            {"city": "Baltimore", "region": "MD",
                "country": "USA", "lat": 39.2904, "lon": -76.6122},
            {"city": "Memphis", "region": "TN", "country": "USA",
                "lat": 35.1495, "lon": -90.0490},
            {"city": "New Orleans", "region": "LA",
                "country": "USA", "lat": 29.9511, "lon": -90.0715},
        ]

        chain_id = make_chain_id()

        # Create chain
        chain = Chain(
            chain_id=chain_id,
            creator_device_id="test_device",
            created_at=datetime.utcnow(),
            started_at=datetime.utcnow(),
        )
        db.session.add(chain)

        # Create 10 steps with different locations
        for i in range(1, 11):
            location = sample_locations[i-1]
            step = ChainStep(
                chain_id=chain_id,
                step=i,
                uuid=str(uuid4()),
                device_id=f"test_device_{i}",
                ip=f"192.168.1.{i}",
                timestamp=datetime.utcnow(),
                race="Black" if i % 2 == 0 else "Non-Black",
                lat=location["lat"],
                lon=location["lon"],
                city=location["city"],
                region=location["region"],
                country=location["country"],
                category=ALLOWED_CATEGORIES[i % len(ALLOWED_CATEGORIES)]
            )
            db.session.add(step)

        db.session.commit()

        # Check what was created
        steps_with_geo = ChainStep.query.filter(
            ChainStep.lat.isnot(None),
            ChainStep.lon.isnot(None)
        ).count()

        return jsonify({
            "status": "ok",
            "message": f"Created test chain {chain_id} with 10 geolocated steps",
            "total_geolocated_steps": steps_with_geo,
            "map_url": f"/dollar/{chain_id}"
        })

    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500


# -----------------------
# Phase 1 API
# -----------------------
@app.route("/api/track", methods=["POST"])
def track():
    # Retired phase-one endpoint did not collect affirmative consent.
    return jsonify(status="error", message="Use the current participation form."), 410


@app.route("/start")
def start():
    device_id, _ = get_or_set_device_id(None)
    existing = Chain.query.filter_by(creator_device_id=device_id).order_by(Chain.created_at.desc()).first()
    target = existing.chain_id if existing else "new"
    return set_device_cookie(redirect(url_for("chain_step", chain_id=target, step=1)), device_id)


@app.route("/api/chain/creator", methods=["POST"])
def check_chain_creator():
    """Check if current device created this chain."""
    data = request.get_json(silent=True) or {}
    chain_id = data.get("chain_id")

    if not chain_id:
        return jsonify({"status": "error", "message": "Missing chain_id"}), 400

    device_id, _ = get_or_set_device_id(None)

    # Check if this device created the chain
    chain = Chain.query.filter_by(
        chain_id=chain_id, creator_device_id=device_id).first()

    return jsonify({
        "status": "ok",
        "is_creator": chain is not None,
        "chain_id": chain_id,
        "device_created": chain.created_at.isoformat() if chain else None
    })


@app.route("/chain/new")
def chain_new():
    # Legacy alias (kept for old links)
    return redirect(url_for("start"))


@app.route("/api/hits")
def hits():
    """Participant counter endpoint."""
    try:
        total_steps = ChainStep.query.filter(ChainStep.data_quality_status == "submission_validated", ChainStep.record_source == "participant_submission").count()
        unique_participants = (
            db.session.query(func.count(func.distinct(
                ChainStep.device_id))).filter(ChainStep.data_quality_status == "submission_validated", ChainStep.record_source == "participant_submission").scalar() or 0
        )
        total_chains = db.session.query(func.count(func.distinct(ChainStep.chain_id))).filter(ChainStep.data_quality_status == "submission_validated", ChainStep.record_source == "participant_submission").scalar() or 0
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
    """Lightweight device gate for UI: detect chain creation status for this device."""
    device_id, _ = get_or_set_device_id(None)

    def reply(payload, status=200):
        resp = make_response(jsonify(payload), status)
        return set_device_cookie(resp, device_id)

    try:
        # Check if device has already created ANY chain
        existing_chains = Chain.query.filter_by(
            creator_device_id=device_id).all()

        if existing_chains:
            # Device already created one or more chains
            recent_chain = max(existing_chains, key=lambda x: x.created_at)

            # Check if chain has steps
            chain_has_steps = ChainStep.query.filter_by(
                chain_id=recent_chain.chain_id).first() is not None

            if not chain_has_steps:
                # Chain exists but has no steps yet (unfinished chain)
                first_url = url_for(
                    "chain_step", chain_id=recent_chain.chain_id, step=1)
                return reply({
                    "status": "has_unfinished_chain",
                    "has_open_chain": True,
                    "chain_id": recent_chain.chain_id,
                    "first_url": first_url,
                    "message": "You already started a chain. Share your link to someone else to keep it moving.",
                }, 200)
            else:
                # Chain already has steps (completed chain)
                return reply({
                    "status": "already_created_chain",
                    "has_open_chain": False,
                    "chain_id": recent_chain.chain_id,
                    "first_url": url_for("chain_step", chain_id=recent_chain.chain_id, step=1),
                    "message": "You've already created a chain. You can only create one chain per device.",
                }, 200)

        # No chains created by this device
        return reply({"status": "ok", "has_open_chain": False}, 200)

    except Exception:
        # If DB isn't ready or error occurs, fail soft
        return reply({"status": "ok", "has_open_chain": False}, 200)


# -----------------------
# Phase 2 API (Chain)
# -----------------------
@app.route("/api/chain/start", methods=["POST"])
def chain_start():
    device_id, _ = get_or_set_device_id(None)
    existing = Chain.query.filter_by(creator_device_id=device_id).order_by(Chain.created_at.desc()).first()
    target = existing.chain_id if existing else "new"
    return set_device_cookie(jsonify(status="ok", chain_id=target, url=url_for("chain_step", chain_id=target, step=1)), device_id)


@app.route("/api/chain/track", methods=["POST"])
def chain_track():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(status="error", message="Invalid submission"), 400
    chain_id = data.get("chain_id")
    uuid = data.get("uuid")
    race = data.get("race")
    category = data.get("category")
    if category == "Education Equity Mentorship Centers":
        category = "Education Equity & Mentorship Centers"
    if not isinstance(chain_id, str) or not chain_id or not isinstance(uuid, str) or not uuid or len(uuid) > 64:
        return jsonify(status="error", message="Missing or invalid required fields"), 400
    if data.get("consent") is not True or race not in ALLOWED_RACES or category not in ALLOWED_CATEGORIES:
        return jsonify(status="error", message="Select a valid identity and category and confirm consent."), 400
    device_id, _ = get_or_set_device_id(None)
    def reply(payload, status=200):
        return set_device_cookie(make_response(jsonify(payload), status), device_id)
    # One bounded IP lookup; failure never blocks participation.
    ip = get_client_ip()
    lat, lon, city, region, country, geo_status = participation_location(ip)
    try:
        if chain_id == "new":
            # Serialize simultaneous creator submissions in PostgreSQL.
            if db.engine.dialect.name == "postgresql":
                db.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:device))"), {"device": device_id})
            chain = Chain.query.filter_by(creator_device_id=device_id).order_by(Chain.created_at.desc()).first()
            if chain is None:
                chain = Chain(chain_id=make_chain_id(), creator_device_id=device_id, started_at=datetime.utcnow())
                db.session.add(chain)
                db.session.flush()
            chain_id = chain.chain_id
        if db.engine.dialect.name == "postgresql":
            db.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:chain))"), {"chain": "chain:" + chain_id})
        chain = Chain.query.filter_by(chain_id=chain_id).with_for_update().first()
        if chain is None:
            # Older versions could write steps without a corresponding chain row.
            first = ChainStep.query.filter_by(chain_id=chain_id).order_by(ChainStep.step.asc()).first()
            if first is None:
                db.session.rollback()
                return reply({"status": "error", "message": "Unknown chain."}, 404)
            # Existing legacy steps remain valid; no invented creator metadata.
        existing = ChainStep.query.filter_by(chain_id=chain_id, device_id=device_id).first()
        if existing:
            result = {"status": "already_participated", "chain_id": chain_id, "your_step": existing.step, "your_category": existing.category}
            db.session.rollback()
            return reply(result, 409)
        assigned = (db.session.query(func.max(ChainStep.step)).filter_by(chain_id=chain_id).scalar() or 0) + 1
        db.session.add(ChainStep(chain_id=chain_id, step=assigned, uuid=uuid, device_id=device_id, ip=ip, race=race, category=category, lat=lat, lon=lon, city=city, region=region, country=country, record_source="participant_submission", data_quality_status="submission_validated", consent_at=datetime.utcnow(), consent_version="2026-12-13-v1", geo_source="ipapi.co" if geo_status == "success" else None, geo_lookup_status=geo_status, app_version=os.environ.get("APP_VERSION", "Tckt12132026")))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return reply({"status": "error", "message": "Concurrent submission; refresh and retry."}, 409)
    except Exception:
        db.session.rollback()
        app.logger.exception("Could not record chain step")
        return reply({"status": "error", "message": "Could not record step. Please retry."}, 500)
    return reply({"status": "ok", "chain_id": chain_id, "step": assigned, "next_url": url_for("chain_step", chain_id=chain_id, step=assigned+1)})


@app.route("/api/chain/continue", methods=["POST"])
def chain_continue():
    # Legacy route bypassed the category and consent form.
    return jsonify(status="error", message="Open the chain link and complete the participation form."), 410


# -----------------------
# ANALYTICS ENDPOINTS
# -----------------------
def research_reporting_scope():
    from sqlalchemy import and_, or_
    validated = and_(ChainStep.data_quality_status == "submission_validated",
                     ChainStep.record_source == "participant_submission")
    if request.args.get("scope") == "recorded":
        return or_(validated, and_(ChainStep.record_source == "legacy",
                    ChainStep.data_quality_status.in_(["suspected_automatic", "legacy_unverified"])))
    return validated


def research_geo_scope():
    from sqlalchemy import and_, or_
    if request.args.get("scope") == "recorded":
        return or_(ChainStep.geo_lookup_status == "success",
                   and_(ChainStep.geo_lookup_status == "legacy_unverified",
                        or_(ChainStep.lat != 0, ChainStep.lon != 0)))
    return ChainStep.geo_lookup_status == "success"


@app.route("/api/analytics/categories", methods=["GET"])
def analytics_categories():
    if not research_export_authorized():
        return jsonify(status="error", message="Unauthorized"), 401
    """Get category statistics for analytics."""
    try:
        # Get category counts
        category_counts = (
            db.session.query(
                ChainStep.category,
                db.func.count(ChainStep.id).label("count")
            )
            .filter(research_reporting_scope(), ChainStep.category.isnot(None))
            .group_by(ChainStep.category)
            .order_by(db.func.count(ChainStep.id).desc())
            .all()
        )

        # Get total steps
        total_steps = db.session.query(
            db.func.count(ChainStep.id)).filter(research_reporting_scope()).scalar() or 0

        # Get category by chain (for pie chart)
        categories_by_chain = {}
        all_chains = db.session.query(ChainStep.chain_id).filter(research_reporting_scope()).distinct().all()

        for chain_tuple in all_chains:
            chain_id = chain_tuple[0]
            # Get the most frequent category in this chain
            chain_category = (
                db.session.query(
                    ChainStep.category,
                    db.func.count(ChainStep.category).label("cat_count")
                )
                .filter_by(chain_id=chain_id)
                .filter(research_reporting_scope(), ChainStep.category.isnot(None))
                .group_by(ChainStep.category)
                .order_by(db.func.count(ChainStep.category).desc())
                .first()
            )

            if chain_category:
                category_name = chain_category[0] or "Uncategorized"
                categories_by_chain[category_name] = categories_by_chain.get(
                    category_name, 0) + 1

        return jsonify({
            "status": "ok",
            "total_steps": total_steps,
            "category_counts": [
                {"category": cat, "count": count}
                for cat, count in category_counts
            ],
            "categories_by_chain": [
                {"category": cat, "chain_count": count}
                for cat, count in categories_by_chain.items()
            ]
        })

    except Exception as e:
        print(f"Error in analytics_categories: {e}")
        return jsonify({
            "status": "error",
            "message": "Failed to load category analytics"
        }), 500


@app.route("/api/analytics/map", methods=["GET"])
def analytics_map():
    if not research_export_authorized():
        return jsonify(status="error", message="Unauthorized"), 401
    """Get map data for all chain steps with locations."""
    try:
        # Get steps with location data
        steps = (
            ChainStep.query
            .filter(
                ChainStep.lat.isnot(None),
                ChainStep.lon.isnot(None),
                research_reporting_scope(),
                research_geo_scope()
            )
            .order_by(ChainStep.timestamp.desc())
            .limit(1000)
            .all()
        )

        # Group by chain for path visualization
        chains_data = {}
        for step in steps:
            if step.chain_id not in chains_data:
                chains_data[step.chain_id] = {
                    "chain_id": step.chain_id,
                    "steps": [],
                    "category": step.category or "Unknown",
                    "length": 0
                }

            chains_data[step.chain_id]["steps"].append({
                "step": step.step,
                "lat": float(step.lat),
                "lon": float(step.lon),
                "city": step.city,
                "region": step.region,
                "country": step.country,
                "race": step.race,
                "category": step.category,
                "timestamp": step.timestamp.isoformat() if step.timestamp else None
            })
            chains_data[step.chain_id]["length"] += 1

        # Convert to list and sort by length
        chains_list = list(chains_data.values())
        chains_list.sort(key=lambda x: x["length"], reverse=True)

        return jsonify({
            "status": "ok",
            "total_located_steps": len(steps),
            # Limit to top 50 chains for performance
            "chains": chains_list[:50],
            "all_points": [
                {
                    "chain_id": step.chain_id,
                    "step": step.step,
                    "lat": float(step.lat),
                    "lon": float(step.lon),
                    "city": step.city,
                    "region": step.region,
                    "country": step.country,
                    "race": step.race,
                    "category": step.category,
                    "timestamp": step.timestamp.isoformat() if step.timestamp else None
                }
                for step in steps[:500]  # Limit points for performance
            ]
        })

    except Exception as e:
        print(f"Error in analytics_map: {e}")
        return jsonify({
            "status": "error",
            "message": "Failed to load map data"
        }), 500


@app.route("/api/analytics/timeline", methods=["GET"])
def analytics_timeline():
    if not research_export_authorized():
        return jsonify(status="error", message="Unauthorized"), 401
    """Get timeline data for activity over time."""
    try:
        # Get steps grouped by day
        timeline_data = (
            db.session.query(
                db.func.date(ChainStep.timestamp).label("date"),
                db.func.count(ChainStep.id).label("count")
            )
            .filter(research_reporting_scope(), ChainStep.timestamp.isnot(None))
            .group_by(db.func.date(ChainStep.timestamp))
            .order_by(db.func.date(ChainStep.timestamp))
            .all()
        )

        # Get race distribution
        race_data = (
            db.session.query(
                ChainStep.race,
                db.func.count(ChainStep.id).label("count")
            )
            .filter(research_reporting_scope())
            .group_by(ChainStep.race)
            .all()
        )

        # Get category distribution over time (last 7 days)
        seven_days_ago = datetime.utcnow() - timedelta(days=7)
        recent_categories = (
            db.session.query(
                ChainStep.category,
                db.func.count(ChainStep.id).label("count")
            )
            .filter(research_reporting_scope(), ChainStep.timestamp >= seven_days_ago)
            .filter(ChainStep.category.isnot(None))
            .group_by(ChainStep.category)
            .order_by(db.func.count(ChainStep.id).desc())
            .all()
        )

        return jsonify({
            "status": "ok",
            "timeline": [
                {"date": str(row.date), "count": row.count}
                for row in timeline_data
            ],
            "races": [
                {"race": race, "count": count}
                for race, count in race_data
            ],
            "recent_categories": [
                {"category": cat, "count": count}
                for cat, count in recent_categories
            ]
        })

    except Exception as e:
        print(f"Error in analytics_timeline: {e}")
        return jsonify({
            "status": "error",
            "message": "Failed to load timeline data"
        }), 500


# -----------------------
# Chain Explorer API
# -----------------------
@app.route("/api/chain/summary", methods=["GET"])
def chain_summary():
    if not research_export_authorized():
        return jsonify(status="error", message="Unauthorized"), 401
    rows = (
        db.session.query(
            ChainStep.chain_id,
            db.func.count(ChainStep.id).label("length"),
            db.func.min(ChainStep.timestamp).label("first_ts"),
            db.func.max(ChainStep.timestamp).label("last_ts"),
        )
        .filter(research_reporting_scope())
        .group_by(ChainStep.chain_id)
        .order_by(db.func.count(ChainStep.id).desc())
        .all()
    )

    total_steps = db.session.query(db.func.count(ChainStep.id)).filter(research_reporting_scope()).scalar() or 0
    total_chains = len(rows)
    longest_chain = max([r.length for r in rows], default=0)
    unique_devices = db.session.query(func.count(func.distinct(ChainStep.device_id))).filter(research_reporting_scope()).scalar() or 0
    located_steps = ChainStep.query.filter(research_reporting_scope(), research_geo_scope(), ChainStep.lat.isnot(None), ChainStep.lon.isnot(None)).count()
    categorized_steps = ChainStep.query.filter(research_reporting_scope(), ChainStep.category.isnot(None), ChainStep.category != "").count()
    complete_steps = ChainStep.query.filter(research_reporting_scope(), research_geo_scope(), ChainStep.lat.isnot(None), ChainStep.lon.isnot(None), ChainStep.category.isnot(None), ChainStep.category != "", ChainStep.race.isnot(None), ChainStep.race != "").count()

    return jsonify({
        "status": "ok",
        "total_chains": total_chains,
        "total_steps_logged": total_steps,
        "longest_chain": longest_chain,
        "unique_devices": unique_devices,
        "located_steps": located_steps,
        "categorized_steps": categorized_steps,
        "complete_steps": complete_steps,
        "chains": [
            {
                "chain_id": r.chain_id,
                "length": r.length,
                "first_ts": r.first_ts.isoformat() if r.first_ts else None,
                "last_ts": r.last_ts.isoformat() if r.last_ts else None,
            }
            for r in rows
        ],
    })


@app.route("/api/chain/<chain_id>", methods=["GET"])
def chain_detail(chain_id):
    if not research_export_authorized():
        # Public chain links need progress only, never individual research attributes.
        steps = ChainStep.query.filter_by(chain_id=chain_id).order_by(ChainStep.step.asc()).all()
        if not steps:
            return jsonify(status="error", message="Chain not found."), 404
        return jsonify(status="ok", chain_id=chain_id, steps=[{"step": s.step} for s in steps])
    steps = (
        ChainStep.query
        .filter_by(chain_id=chain_id)
        .filter(research_reporting_scope())
        .order_by(ChainStep.step.asc())
        .all()
    )

    if not steps:
        return jsonify({
            "status": "error",
            "message": "Chain not found."
        }), 404

    return jsonify({
        "status": "ok",
        "chain_id": chain_id,
        "steps": [
            {
                "chain_id": s.chain_id,
                "step": s.step,
                "race": s.race,
                "category": s.category,
                "lat": float(s.lat) if s.lat not in (None, "", "None") else None,
                "lon": float(s.lon) if s.lon not in (None, "", "None") else None,
                "city": s.city,
                "region": s.region,
                "country": s.country,
                "timestamp": s.timestamp.isoformat() if s.timestamp else None,
                "data_quality_status": s.data_quality_status,
            }
            for s in steps
        ],
    })


# -----------------------
# Contact Form
# -----------------------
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
# Reset & Data APIs
# -----------------------
@app.route("/api/chains", methods=["GET"])
def api_chains():
    if not research_export_authorized():
        return jsonify(status="error", message="Unauthorized"), 401
    query = ChainStep.query.filter(research_reporting_scope())
    if request.args.get("download") == "1":
        if request.args.get("scope") != "validated":
            query = ChainStep.query
        if request.args.get("chain_id"):
            query = query.filter(ChainStep.chain_id == request.args["chain_id"])
        steps = query.order_by(ChainStep.timestamp.desc().nullslast(), ChainStep.id.desc()).all()
    else:
        steps = query.order_by(ChainStep.chain_id.asc(), ChainStep.step.asc()).all()

    print("API /api/chains returning rows:", len(steps))  # DEBUG

    return jsonify([
        {
            "chain_id": s.chain_id,
            "step": s.step,
            "race": s.race,
            "category": s.category,
            "city": s.city,
            "region": s.region,
            "country": s.country,
            "lat": s.lat,
            "lon": s.lon,
            "timestamp": s.timestamp.isoformat() if s.timestamp else None,
            **({"data_quality_status": s.data_quality_status} if request.args.get("download") != "1" else {})
        }
        for s in steps
    ])


def research_export_authorized():
    expected = os.environ.get("RESEARCH_EXPORT_TOKEN", "")
    supplied = request.headers.get("Authorization", "")
    return bool(expected) and secrets.compare_digest(supplied.encode("utf-8"), ("Bearer " + expected).encode("utf-8"))


@app.route("/api/research/export", methods=["GET"])
def research_export():
    if not research_export_authorized():
        return jsonify(status="error", message="Unauthorized"), 401
    def serialize(row):
        return {column.name: (value.isoformat() if hasattr(value, "isoformat") else value)
                for column in row.__table__.columns
                for value in [getattr(row, column.name)]}
    audit = request.args.get("scope") == "audit"
    validated = request.args.get("scope") == "validated"
    query = ChainStep.query
    if validated:
        query = query.filter(ChainStep.data_quality_status == "submission_validated",
                             ChainStep.record_source == "participant_submission")
    steps = query.order_by(ChainStep.timestamp.desc().nullslast(), ChainStep.id.desc()).all()
    chains = Chain.query
    if validated:
        chains = chains.filter(Chain.chain_id.in_({row.chain_id for row in steps}))
    def export_step(row):
        data = serialize(row)
        if not audit:
            data.pop("data_quality_status", None)
        return data
    response = jsonify({
        "chain_steps": [export_step(row) for row in steps],
        "chains": [serialize(row) for row in chains.order_by(Chain.created_at.desc().nullslast(), Chain.id.desc()).all()],
        "phase1_visits": [serialize(row) for row in Phase1Visit.query.order_by(Phase1Visit.timestamp.desc().nullslast(), Phase1Visit.id.desc()).all()] if not validated else [],
        "research_incidents": [serialize(row) for row in ResearchIncident.query.order_by(ResearchIncident.ticket).all()],
        "export_scope": "validated" if validated else ("audit" if audit else "all_stored_records"),
        "export_notice": "Validated submissions only." if validated else "Includes unverified, suspected automatic and controlled QA records; not a validated research dataset."
    })
    response.headers["Cache-Control"] = "no-store"
    return response


@app.after_request
def attach_analytics(response):
    if request.path.startswith(("/api/", "/debug/")) or request.path == "/chains":
        response.headers["Cache-Control"] = "no-store"
    # Never send research pages, identifiers, query strings or form data to GA.
    import re
    measurement = os.environ.get("GA_MEASUREMENT_ID", "")
    if not re.fullmatch(r"G-[A-Z0-9]+", measurement):
        return response
    if request.path not in {"/", "/start", "/about", "/project", "/privacy", "/thanks"}:
        return response
    if response.status_code != 200 or response.mimetype != "text/html":
        return response
    html = response.get_data(as_text=True)
    if "</body>" not in html:
        return response
    snippet = """<div id="bd-analytics-choice" style="padding:12px;text-align:center">
      Optional website analytics: <button type="button" id="bd-ga-yes">Allow</button>
      <button type="button" id="bd-ga-no">Decline</button>
    </div><script src="/static/research_analytics.js" data-measurement-id="MEASUREMENT_PLACEHOLDER"></script>""".replace("MEASUREMENT_PLACEHOLDER", measurement)
    response.set_data(html.replace("</body>", snippet + "</body>", 1))
    return response


@app.route("/api/reset", methods=["POST"])
def reset():
    return jsonify(status="error", message="Database reset is disabled."), 403


if __name__ == "__main__":
    # In production Heroku uses gunicorn; this is for local dev only.
    app.run(host="0.0.0.0", port=5000, debug=True)
