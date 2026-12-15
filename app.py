import hmac
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import (
    LoginManager,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from sqlalchemy import func, text
from werkzeug.utils import secure_filename

from config import Config
from models import Booking, BookingDispatch, DriverProfile, User, Vehicle, db
from nepal_data import (
    DISTRICTS,
    DISTRICTS_BY_ID,
    LOCAL_LEVELS,
    LOCAL_LEVELS_BY_ID,
    PROVINCES,
    PROVINCES_BY_ID,
    get_compact_locations_payload,
    validate_nepal_location,
)

VEHICLE_CATEGORIES = ["Cars", "SUVs", "Jeeps", "Vans", "Buses", "Auto Rickshaw"]
BOOKING_STATUSES = [
    "Pending",
    "No Drivers Available",
    "Accepted",
    "Arrived",
    "Started",
    "Approved",
    "Completed",
    "Rejected",
    "Cancelled",
]
RIDE_ACTIVE_STATUSES = ("Approved", "Confirmed", "Accepted", "Arrived", "Started")
DRIVER_TRANSMISSIONS = ["Manual", "Automatic", "4WD Manual"]
DRIVER_FUELS = ["Petrol", "Diesel", "Electric", "CNG / Hybrid"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _mask_customer_name(full_name: str) -> str:
    parts = [p for p in (full_name or "").strip().split() if p]
    if not parts:
        return "Customer"
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]} {parts[-1][0].upper()}."


def _is_safe_next_url(target: str | None) -> bool:
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/")


def _normalize_mobile(raw: str) -> str:
    cleaned = re.sub(r"[\s\-()]+", "", raw.strip())
    if cleaned.startswith("+977"):
        cleaned = cleaned[4:]
    return cleaned


def _available_image_choices(upload_folder: str) -> list[str]:
    folder = Path(upload_folder)
    if not folder.exists():
        return []
    allowed = {".jpg", ".jpeg", ".png", ".webp", ".svg"}
    return sorted(
        p.name
        for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in allowed and p.name != "logo.svg"
    )


def _generate_booking_reference() -> str:
    today_part = datetime.utcnow().strftime("%Y%m%d")
    for _ in range(10):
        suffix = secrets.token_hex(2).upper()
        ref = f"GAS-{today_part}-{suffix}"
        if not Booking.query.filter_by(booking_reference=ref).first():
            return ref
    return f"GAS-{today_part}-{secrets.token_hex(4).upper()}"


def _has_confirmed_conflict(
    vehicle_id: int,
    pickup_date: date,
    return_date: date,
    exclude_booking_id: int | None = None,
) -> Booking | None:
    query = Booking.query.filter(
        Booking.vehicle_id == vehicle_id,
        Booking.status.in_(RIDE_ACTIVE_STATUSES),
        Booking.pickup_date <= return_date,
        Booking.return_date >= pickup_date,
    )
    if exclude_booking_id is not None:
        query = query.filter(Booking.id != exclude_booking_id)
    return query.first()


def _driver_has_date_conflict(
    driver_user_id: int,
    pickup_date: date,
    return_date: date,
    exclude_booking_id: int | None = None,
) -> Booking | None:
    query = Booking.query.filter(
        Booking.driver_id == driver_user_id,
        Booking.status.in_(RIDE_ACTIVE_STATUSES),
        Booking.pickup_date <= return_date,
        Booking.return_date >= pickup_date,
    )
    if exclude_booking_id is not None:
        query = query.filter(Booking.id != exclude_booking_id)
    return query.first()


def _driver_matches_pickup_location(profile: DriverProfile, booking: Booking) -> bool:
    if profile.serves_all_nepal:
        return True

    pickup_prov = (booking.pickup_province or "").strip().lower()
    pickup_dist = (booking.pickup_district or "").strip().lower()
    pickup_ll = (booking.pickup_local_level or "").strip().lower()
    pickup_text = (booking.pickup_location or "").strip().lower()

    drv_prov = (profile.service_province or "").strip().lower()
    drv_dist = (profile.service_district or "").strip().lower()
    drv_ll = (profile.service_local_level or "").strip().lower()
    drv_area = (profile.service_area or "").strip().lower()

    if not any((drv_prov, drv_dist, drv_ll, drv_area)):
        return False

    # Structured Nepal administrative match (exact District or Local Level)
    if pickup_dist and drv_dist:
        return pickup_dist == drv_dist
    if pickup_ll and drv_ll:
        return pickup_ll == drv_ll
    if pickup_prov and drv_prov and not drv_dist:
        return pickup_prov == drv_prov

    # Manual pickup location matched against driver's Nepal hierarchy or service area keywords
    if drv_area:
        area_tokens = [tok.strip() for tok in re.split(r"[,;/]+", drv_area) if len(tok.strip()) >= 2]
        if any(tok in pickup_text for tok in area_tokens):
            return True
    if drv_ll and drv_ll in pickup_text:
        return True
    if drv_dist:
        if drv_dist in pickup_text:
            return True
        # Also recognize local level names within the driver's district (e.g., "Pokhara" for Kaski)
        for ll in LOCAL_LEVELS:
            dist_obj = DISTRICTS_BY_ID.get(ll["district_id"])
            if dist_obj and dist_obj["name_en"].lower() == drv_dist:
                if ll["name_en"].lower() in pickup_text or ll["full_name_en"].lower() in pickup_text:
                    return True
    if drv_prov and not drv_dist and drv_prov in pickup_text:
        return True

    return False


def _find_eligible_drivers_for_booking(booking: Booking, vehicle: Vehicle) -> list[User]:
    needed_seats = booking.passenger_count or 1
    candidates = (
        User.query.join(DriverProfile, DriverProfile.user_id == User.id)
        .filter(
            User.role == "driver",
            DriverProfile.approval_status == "Approved",
            DriverProfile.is_online.is_(True),
            DriverProfile.vehicle_category == vehicle.category,
            DriverProfile.passenger_capacity >= needed_seats,
        )
        .order_by(User.id.asc())
        .all()
    )
    eligible: list[User] = []
    for drv in candidates:
        profile = drv.driver_profile
        if not profile:
            continue
        if not _driver_matches_pickup_location(profile, booking):
            continue
        if _driver_has_date_conflict(drv.id, booking.pickup_date, booking.return_date, exclude_booking_id=booking.id):
            continue
        eligible.append(drv)
    return eligible


def create_app(auto_seed: bool = True) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)

    db.init_app(app)

    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = "login"
    login_manager.login_message = "Please log in to continue."
    login_manager.login_message_category = "warning"

    @login_manager.user_loader
    def load_user(user_id: str) -> User | None:
        if not user_id.isdigit():
            return None
        return db.session.get(User, int(user_id))

    def get_csrf_token() -> str:
        token = session.get("_csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf_token"] = token
        return token

    @app.before_request
    def verify_csrf_on_post() -> None:
        if request.method == "POST":
            session_token = session.get("_csrf_token", "")
            form_token = request.form.get("_csrf_token", "")
            if (
                not session_token
                or not form_token
                or not hmac.compare_digest(session_token, form_token)
            ):
                abort(400, description="Invalid or missing security token. Please refresh and try again.")

    @app.context_processor
    def inject_template_globals() -> dict:
        maps_key = (
            os.environ.get("VITE_GOOGLE_MAPS_API_KEY")
            or os.environ.get("GOOGLE_MAPS_API_KEY")
            or app.config.get("GOOGLE_MAPS_API_KEY", "")
        )
        return {
            "csrf_token": get_csrf_token,
            "categories": VEHICLE_CATEGORIES,
            "current_year": datetime.utcnow().year,
            "today_iso": date.today().isoformat(),
            "google_maps_api_key": maps_key,
            "mask_customer_name": _mask_customer_name,
        }

    def admin_required(view_func):
        @wraps(view_func)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_admin:
                abort(403)
            return view_func(*args, **kwargs)

        return wrapped

    def driver_required(view_func):
        @wraps(view_func)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_driver:
                abort(403)
            return view_func(*args, **kwargs)

        return wrapped

    def customer_required(view_func):
        @wraps(view_func)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_customer:
                abort(403)
            return view_func(*args, **kwargs)

        return wrapped

    def _ensure_booking_location_columns() -> None:
        existing_cols = {
            row[1]
            for row in db.session.execute(text("PRAGMA table_info(bookings)")).fetchall()
        }
        migrations = (
            ("driver_id", "INTEGER"),
            ("driver_assigned_at", "DATETIME"),
            ("pickup_lat", "REAL"),
            ("pickup_lng", "REAL"),
            ("destination_lat", "REAL"),
            ("destination_lng", "REAL"),
            ("pickup_province", "TEXT"),
            ("pickup_district", "TEXT"),
            ("pickup_local_level", "TEXT"),
            ("pickup_ward", "INTEGER"),
            ("pickup_tole", "TEXT"),
            ("destination_province", "TEXT"),
            ("destination_district", "TEXT"),
            ("destination_local_level", "TEXT"),
            ("destination_ward", "INTEGER"),
            ("destination_tole", "TEXT"),
            ("pickup_time", "TEXT"),
            ("passenger_count", "INTEGER"),
        )
        for col, col_type in migrations:
            if col not in existing_cols:
                db.session.execute(text(f"ALTER TABLE bookings ADD COLUMN {col} {col_type}"))

        db.session.execute(text("UPDATE bookings SET status = 'Approved' WHERE status = 'Confirmed'"))

        existing_v_cols = {
            row[1]
            for row in db.session.execute(text("PRAGMA table_info(vehicles)")).fetchall()
        }
        v_migrations = (
            ("location_province", "TEXT"),
            ("location_district", "TEXT"),
            ("location_local_level", "TEXT"),
            ("location_ward", "INTEGER"),
            ("serves_all_nepal", "INTEGER NOT NULL DEFAULT 1"),
        )
        for col, col_type in v_migrations:
            if col not in existing_v_cols:
                db.session.execute(text(f"ALTER TABLE vehicles ADD COLUMN {col} {col_type}"))
        db.session.commit()

        # Idempotent backfill of base locations for seeded vehicles without overwriting existing edits
        from seed import SAMPLE_VEHICLES

        sample_by_plate = {item["plate_number"]: item for item in SAMPLE_VEHICLES}
        updated_any = False
        for v in Vehicle.query.filter(Vehicle.location_province.is_(None)).all():
            meta = sample_by_plate.get(v.plate_number)
            if meta:
                v.location_province = meta.get("location_province")
                v.location_district = meta.get("location_district")
                v.location_local_level = meta.get("location_local_level")
                v.location_ward = meta.get("location_ward")
                v.serves_all_nepal = bool(meta.get("serves_all_nepal", True))
                updated_any = True
        if updated_any:
            db.session.commit()

    with app.app_context():
        db.create_all()
        _ensure_booking_location_columns()
        if auto_seed and Vehicle.query.count() == 0:
            from seed import seed_database

            seed_database()

    # ------------------------------------------------------------------
    # Public Routes
    # ------------------------------------------------------------------

    @app.route("/")
    def home():
        featured_vehicles = (
            Vehicle.query.filter_by(is_active=True)
            .order_by(Vehicle.id.asc())
            .limit(9)
            .all()
        )
        category_counts = dict(
            db.session.query(Vehicle.category, func.count(Vehicle.id))
            .filter(Vehicle.is_active.is_(True))
            .group_by(Vehicle.category)
            .all()
        )
        total_active_vehicles = Vehicle.query.filter_by(is_active=True).count()
        online_drivers_count = DriverProfile.query.filter_by(
            approval_status="Approved", is_online=True
        ).count()
        return render_template(
            "home.html",
            featured_vehicles=featured_vehicles,
            category_counts=category_counts,
            total_active_vehicles=total_active_vehicles,
            online_drivers_count=online_drivers_count,
        )

    @app.route("/continue/customer")
    def continue_as_customer():
        if current_user.is_authenticated:
            if current_user.is_driver:
                flash(
                    "You are currently signed in as a Driver. Please log out first to continue as a Customer.",
                    "warning",
                )
                return redirect(url_for("driver_dashboard"))
            if current_user.is_admin:
                return redirect(url_for("admin_dashboard"))
            return redirect(url_for("vehicles"))
        return redirect(url_for("vehicles"))

    @app.route("/continue/driver")
    def continue_as_driver():
        if current_user.is_authenticated:
            if current_user.is_driver:
                return redirect(url_for("driver_dashboard"))
            if current_user.is_customer:
                flash(
                    "You are currently signed in as a Customer. Please log out first to access the Driver portal.",
                    "warning",
                )
                return redirect(url_for("dashboard"))
            if current_user.is_admin:
                return redirect(url_for("admin_dashboard"))
        return redirect(url_for("driver_login"))

    @app.route("/vehicles")
    def vehicles():
        q = request.args.get("q", "").strip()
        category = request.args.get("category", "").strip()
        min_capacity_raw = request.args.get("min_capacity", "").strip()
        sort = request.args.get("sort", "featured").strip()

        loc_mode = request.args.get("loc_mode", "hierarchy").strip().lower()
        if loc_mode not in ("hierarchy", "manual"):
            loc_mode = "hierarchy"
        loc_province_id = request.args.get("loc_province_id", "").strip()
        loc_district_id = request.args.get("loc_district_id", "").strip()
        loc_local_level_id = request.args.get("loc_local_level_id", "").strip()
        loc_ward_raw = request.args.get("loc_ward", "").strip()
        loc_text = request.args.get("loc_text", "").strip()

        query = Vehicle.query.filter_by(is_active=True)

        if q:
            like = f"%{q}%"
            query = query.filter(
                db.or_(
                    Vehicle.name.ilike(like),
                    Vehicle.category.ilike(like),
                    Vehicle.description.ilike(like),
                    Vehicle.fuel_type.ilike(like),
                )
            )
        if category and category in VEHICLE_CATEGORIES:
            query = query.filter(Vehicle.category == category)

        if min_capacity_raw:
            if min_capacity_raw.isdigit() and int(min_capacity_raw) >= 1:
                min_capacity = int(min_capacity_raw)
                query = query.filter(Vehicle.passenger_capacity >= min_capacity)
            else:
                flash(
                    "Please enter a positive whole number for Number of Passengers, or leave it empty for Any Capacity.",
                    "warning",
                )

        # Location filter (All Nepal, Cascading Hierarchy, or Manual Location)
        location_summary = "All Nepal"
        if loc_mode == "manual" and loc_text:
            lowered = loc_text.lower()
            if lowered in ("all nepal", "nepal", "सबै नेपाल", "नेपाल"):
                location_summary = "All Nepal"
            else:
                location_summary = loc_text
                matched_provinces = [
                    p["name_en"]
                    for p in PROVINCES
                    if lowered in p["name_en"].lower() or lowered in p["name_ne"].lower()
                ]
                matched_districts = [
                    d["name_en"]
                    for d in DISTRICTS
                    if lowered in d["name_en"].lower() or lowered in d["name_ne"].lower()
                ]
                matched_local_levels = [
                    ll["full_name_en"]
                    for ll in LOCAL_LEVELS
                    if lowered in ll["full_name_en"].lower()
                    or lowered in ll["name_en"].lower()
                    or lowered in ll["full_name_ne"].lower()
                    or lowered in ll["name_ne"].lower()
                ]
                is_known_nepal_place = bool(
                    matched_provinces or matched_districts or matched_local_levels
                )
                like_loc = f"%{loc_text}%"
                loc_clauses = [
                    Vehicle.location_province.ilike(like_loc),
                    Vehicle.location_district.ilike(like_loc),
                    Vehicle.location_local_level.ilike(like_loc),
                    Vehicle.description.ilike(like_loc),
                ]
                if matched_provinces:
                    loc_clauses.append(Vehicle.location_province.in_(matched_provinces))
                if matched_districts:
                    loc_clauses.append(Vehicle.location_district.in_(matched_districts))
                if matched_local_levels:
                    loc_clauses.append(Vehicle.location_local_level.in_(matched_local_levels))
                if is_known_nepal_place:
                    loc_clauses.append(Vehicle.serves_all_nepal.is_(True))
                query = query.filter(db.or_(*loc_clauses))
        elif loc_mode == "hierarchy" and loc_province_id.isdigit():
            province = PROVINCES_BY_ID.get(int(loc_province_id))
            if province:
                district = (
                    DISTRICTS_BY_ID.get(int(loc_district_id))
                    if loc_district_id.isdigit()
                    else None
                )
                if district and district["province_id"] != province["id"]:
                    district = None
                    loc_district_id = ""

                local_level = (
                    LOCAL_LEVELS_BY_ID.get(int(loc_local_level_id))
                    if district and loc_local_level_id.isdigit()
                    else None
                )
                if local_level and local_level["district_id"] != district["id"]:
                    local_level = None
                    loc_local_level_id = ""

                ward_num = None
                if local_level and loc_ward_raw.isdigit():
                    w = int(loc_ward_raw)
                    if 1 <= w <= local_level["ward_count"]:
                        ward_num = w
                    else:
                        loc_ward_raw = ""
                else:
                    loc_ward_raw = ""

                if local_level and ward_num is not None:
                    location_summary = f"Ward {ward_num}, {local_level['full_name_en']}, {district['name_en']}"
                    query = query.filter(
                        db.or_(
                            Vehicle.serves_all_nepal.is_(True),
                            db.and_(
                                Vehicle.location_local_level == local_level["full_name_en"],
                                Vehicle.location_ward == ward_num,
                            ),
                        )
                    )
                elif local_level:
                    location_summary = f"{local_level['full_name_en']}, {district['name_en']}"
                    query = query.filter(
                        db.or_(
                            Vehicle.serves_all_nepal.is_(True),
                            Vehicle.location_local_level == local_level["full_name_en"],
                        )
                    )
                elif district:
                    location_summary = f"{district['name_en']}, {province['name_en']}"
                    query = query.filter(
                        db.or_(
                            Vehicle.serves_all_nepal.is_(True),
                            Vehicle.location_district == district["name_en"],
                        )
                    )
                else:
                    location_summary = province["name_en"]
                    query = query.filter(
                        db.or_(
                            Vehicle.serves_all_nepal.is_(True),
                            Vehicle.location_province == province["name_en"],
                        )
                    )

        if sort == "price_asc":
            query = query.order_by(Vehicle.price_per_day.asc())
        elif sort == "price_desc":
            query = query.order_by(Vehicle.price_per_day.desc())
        elif sort == "capacity_desc":
            query = query.order_by(Vehicle.passenger_capacity.desc())
        else:
            query = query.order_by(Vehicle.id.asc())

        vehicle_list = query.all()
        return render_template(
            "vehicles.html",
            vehicles=vehicle_list,
            nepal_locations=get_compact_locations_payload(),
            location_summary=location_summary,
            filters={
                "q": q,
                "category": category,
                "min_capacity": min_capacity_raw,
                "sort": sort,
                "loc_mode": loc_mode,
                "loc_province_id": loc_province_id,
                "loc_district_id": loc_district_id,
                "loc_local_level_id": loc_local_level_id,
                "loc_ward": loc_ward_raw,
                "loc_text": loc_text,
            },
        )

    @app.route("/vehicles/<int:vehicle_id>", methods=["GET", "POST"])
    def vehicle_detail(vehicle_id: int):
        vehicle = db.session.get(Vehicle, vehicle_id)
        if not vehicle or (not vehicle.is_active and not (current_user.is_authenticated and current_user.is_admin)):
            abort(404)

        upcoming_confirmed = (
            Booking.query.filter(
                Booking.vehicle_id == vehicle.id,
                Booking.status.in_(("Approved", "Confirmed")),
                Booking.return_date >= date.today(),
            )
            .order_by(Booking.pickup_date.asc())
            .all()
        )

        def _parse_coord(raw_val: str | None, min_val: float, max_val: float) -> float | None:
            if not raw_val:
                return None
            try:
                num = float(raw_val.strip())
                if min_val <= num <= max_val:
                    return round(num, 6)
            except ValueError:
                return None
            return None

        form_data = {
            "pickup_mode": "choose",
            "pickup_manual": "",
            "pickup_province_id": "",
            "pickup_district_id": "",
            "pickup_local_level_id": "",
            "pickup_ward": "",
            "pickup_tole": "",
            "destination_mode": "choose",
            "destination_manual": "",
            "destination_province_id": "",
            "destination_district_id": "",
            "destination_local_level_id": "",
            "destination_ward": "",
            "destination_tole": "",
            "pickup_location": "",
            "destination": "",
            "pickup_lat": "",
            "pickup_lng": "",
            "destination_lat": "",
            "destination_lng": "",
            "pickup_date": date.today().isoformat(),
            "return_date": date.today().isoformat(),
            "pickup_time": "08:00",
            "passenger_count": str(vehicle.passenger_capacity),
            "notes": "",
        }

        if request.method == "POST":
            if not current_user.is_authenticated:
                flash(
                    "Please log in as a customer to submit a vehicle booking request.",
                    "warning",
                )
                return redirect(url_for("login", next=url_for("vehicle_detail", vehicle_id=vehicle.id)))

            if not current_user.is_customer:
                flash(
                    "Only customer accounts can submit vehicle booking requests.",
                    "warning",
                )
                return redirect(url_for("vehicle_detail", vehicle_id=vehicle.id))

            pickup_mode = request.form.get("pickup_mode", "choose").strip().lower()
            if pickup_mode not in ("choose", "manual"):
                pickup_mode = "choose"
            pickup_manual = request.form.get("pickup_manual", "").strip()
            pickup_province_id = request.form.get("pickup_province_id", "").strip()
            pickup_district_id = request.form.get("pickup_district_id", "").strip()
            pickup_local_level_id = request.form.get("pickup_local_level_id", "").strip()
            pickup_ward_raw = request.form.get("pickup_ward", "").strip()
            pickup_tole = request.form.get("pickup_tole", "").strip()

            destination_mode = request.form.get("destination_mode", "choose").strip().lower()
            if destination_mode not in ("choose", "manual"):
                destination_mode = "choose"
            destination_manual = request.form.get("destination_manual", "").strip()
            destination_province_id = request.form.get("destination_province_id", "").strip()
            destination_district_id = request.form.get("destination_district_id", "").strip()
            destination_local_level_id = request.form.get("destination_local_level_id", "").strip()
            destination_ward_raw = request.form.get("destination_ward", "").strip()
            destination_tole = request.form.get("destination_tole", "").strip()

            pickup_lat_raw = request.form.get("pickup_lat", "").strip()
            pickup_lng_raw = request.form.get("pickup_lng", "").strip()
            destination_lat_raw = request.form.get("destination_lat", "").strip()
            destination_lng_raw = request.form.get("destination_lng", "").strip()
            pickup_date_raw = request.form.get("pickup_date", "").strip()
            return_date_raw = request.form.get("return_date", "").strip()
            pickup_time_raw = request.form.get("pickup_time", "08:00").strip()
            passenger_count_raw = request.form.get("passenger_count", str(vehicle.passenger_capacity)).strip()
            notes = request.form.get("notes", "").strip()

            form_data = {
                "pickup_mode": pickup_mode,
                "pickup_manual": pickup_manual,
                "pickup_province_id": pickup_province_id,
                "pickup_district_id": pickup_district_id,
                "pickup_local_level_id": pickup_local_level_id,
                "pickup_ward": pickup_ward_raw,
                "pickup_tole": pickup_tole,
                "destination_mode": destination_mode,
                "destination_manual": destination_manual,
                "destination_province_id": destination_province_id,
                "destination_district_id": destination_district_id,
                "destination_local_level_id": destination_local_level_id,
                "destination_ward": destination_ward_raw,
                "destination_tole": destination_tole,
                "pickup_location": request.form.get("pickup_location", "").strip(),
                "destination": request.form.get("destination", "").strip(),
                "pickup_lat": pickup_lat_raw,
                "pickup_lng": pickup_lng_raw,
                "destination_lat": destination_lat_raw,
                "destination_lng": destination_lng_raw,
                "pickup_date": pickup_date_raw,
                "return_date": return_date_raw,
                "pickup_time": pickup_time_raw,
                "passenger_count": passenger_count_raw,
                "notes": notes,
            }

            errors: list[str] = []
            if not vehicle.is_active:
                errors.append("This vehicle is currently unavailable for booking.")

            pickup_loc = validate_nepal_location("pickup", request.form, errors)
            dest_loc = validate_nepal_location("destination", request.form, errors)

            pickup_dt = None
            return_dt = None
            try:
                pickup_dt = date.fromisoformat(pickup_date_raw)
            except ValueError:
                errors.append("Please select a valid pickup date.")
            try:
                return_dt = date.fromisoformat(return_date_raw)
            except ValueError:
                errors.append("Please select a valid return date.")

            if pickup_dt and pickup_dt < date.today():
                errors.append("Pickup date cannot be in the past.")
            if pickup_dt and return_dt and return_dt < pickup_dt:
                errors.append("Return date must be on or after the pickup date.")

            if not re.match(r"^\d{2}:\d{2}$", pickup_time_raw):
                errors.append("Please select a valid pickup time.")

            passenger_count = None
            if passenger_count_raw.isdigit():
                pc_val = int(passenger_count_raw)
                if 1 <= pc_val <= vehicle.passenger_capacity:
                    passenger_count = pc_val
                else:
                    errors.append(
                        f"Passenger count must be between 1 and {vehicle.passenger_capacity} for this vehicle."
                    )
            else:
                errors.append("Please enter a valid whole number for passenger count.")

            if not errors and pickup_dt and return_dt:
                conflict = _has_confirmed_conflict(vehicle.id, pickup_dt, return_dt)
                if conflict:
                    errors.append(
                        f"This vehicle already has an approved booking from "
                        f"{conflict.pickup_date.strftime('%b %d, %Y')} to "
                        f"{conflict.return_date.strftime('%b %d, %Y')}. "
                        f"Please choose different dates."
                    )

            if errors:
                for err in errors:
                    flash(err, "error")
            else:
                rental_days = (return_dt - pickup_dt).days + 1
                total_price = round(rental_days * vehicle.price_per_day, 2)
                booking = Booking(
                    booking_reference=_generate_booking_reference(),
                    user_id=current_user.id,
                    vehicle_id=vehicle.id,
                    pickup_location=pickup_loc["formatted"],
                    destination=dest_loc["formatted"],
                    pickup_province=pickup_loc["province"],
                    pickup_district=pickup_loc["district"],
                    pickup_local_level=pickup_loc["local_level"],
                    pickup_ward=pickup_loc["ward"],
                    pickup_tole=pickup_loc["tole"],
                    destination_province=dest_loc["province"],
                    destination_district=dest_loc["district"],
                    destination_local_level=dest_loc["local_level"],
                    destination_ward=dest_loc["ward"],
                    destination_tole=dest_loc["tole"],
                    pickup_lat=_parse_coord(pickup_lat_raw, -90.0, 90.0),
                    pickup_lng=_parse_coord(pickup_lng_raw, -180.0, 180.0),
                    destination_lat=_parse_coord(destination_lat_raw, -90.0, 90.0),
                    destination_lng=_parse_coord(destination_lng_raw, -180.0, 180.0),
                    pickup_date=pickup_dt,
                    return_date=return_dt,
                    pickup_time=pickup_time_raw,
                    passenger_count=passenger_count,
                    rental_days=rental_days,
                    total_price=total_price,
                    notes=notes or None,
                    status="Pending",
                )

                eligible_drivers = _find_eligible_drivers_for_booking(booking, vehicle)
                if eligible_drivers:
                    booking.status = "Pending"
                    db.session.add(booking)
                    db.session.flush()
                    for drv in eligible_drivers:
                        db.session.add(
                            BookingDispatch(
                                booking_id=booking.id,
                                driver_id=drv.id,
                                status="Pending",
                            )
                        )
                    db.session.commit()
                    flash(
                        f"Booking request {booking.booking_reference} submitted and sent to "
                        f"{len(eligible_drivers)} available driver(s). You will be notified once a driver accepts.",
                        "success",
                    )
                else:
                    booking.status = "No Drivers Available"
                    db.session.add(booking)
                    db.session.commit()
                    flash(
                        f"No drivers currently available for {vehicle.category} at your selected pickup location. "
                        f"Your request ({booking.booking_reference}) has been recorded as 'No Drivers Available'.",
                        "warning",
                    )

                return redirect(url_for("booking_detail", booking_id=booking.id))

        return render_template(
            "vehicle_detail.html",
            vehicle=vehicle,
            upcoming_confirmed=upcoming_confirmed,
            form_data=form_data,
            nepal_locations=get_compact_locations_payload(),
        )

    @app.route("/maps/reverse-geocode")
    @login_required
    def reverse_geocode_location():
        lat_raw = request.args.get("lat", "").strip()
        lng_raw = request.args.get("lng", "").strip()
        try:
            lat = float(lat_raw)
            lng = float(lng_raw)
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
                raise ValueError("Out of range")
        except ValueError:
            return jsonify({"error": "Invalid coordinates"}), 400

        maps_key = (
            os.environ.get("VITE_GOOGLE_MAPS_API_KEY")
            or os.environ.get("GOOGLE_MAPS_API_KEY")
            or app.config.get("GOOGLE_MAPS_API_KEY", "")
        )
        if not maps_key:
            return jsonify({"error": "Google Maps API key not configured"}), 503

        # Primary: Geocoding API v4 (recommended modern endpoint)
        v4_url = (
            "https://geocode.googleapis.com/v4/geocode/location?"
            + urllib.parse.urlencode(
                {
                    "location.latitude": f"{lat:.6f}",
                    "location.longitude": f"{lng:.6f}",
                    "languageCode": "en",
                }
            )
        )
        v4_req = urllib.request.Request(
            v4_url,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": maps_key,
                "X-Goog-FieldMask": "results.placeId,results.formattedAddress",
                "X-Goog-Maps-Solution-ID": "gmp_mcp_codeassist_v1_aistudio",
            },
        )
        try:
            with urllib.request.urlopen(v4_req, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                results = payload.get("results") or []
                if results and results[0].get("formattedAddress"):
                    return jsonify(
                        {
                            "formatted_address": results[0]["formattedAddress"],
                            "place_id": results[0].get("placeId", ""),
                            "lat": round(lat, 6),
                            "lng": round(lng, 6),
                        }
                    )
        except urllib.error.HTTPError as err:
            if err.code == 429:
                return jsonify({"error": "RESOURCE_EXHAUSTED"}), 429
        except Exception:
            pass

        # Fallback: standard Geocoding REST API
        legacy_url = (
            "https://maps.googleapis.com/maps/api/geocode/json?"
            + urllib.parse.urlencode(
                {
                    "latlng": f"{lat:.6f},{lng:.6f}",
                    "language": "en",
                    "key": maps_key,
                }
            )
        )
        try:
            with urllib.request.urlopen(legacy_url, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                status_val = payload.get("status", "")
                if status_val == "OVER_QUERY_LIMIT":
                    return jsonify({"error": "OVER_QUERY_LIMIT"}), 429
                results = payload.get("results") or []
                if status_val == "OK" and results:
                    return jsonify(
                        {
                            "formatted_address": results[0].get("formatted_address", ""),
                            "place_id": results[0].get("place_id", ""),
                            "lat": round(lat, 6),
                            "lng": round(lng, 6),
                        }
                    )
        except urllib.error.HTTPError as err:
            if err.code == 429:
                return jsonify({"error": "RESOURCE_EXHAUSTED"}), 429
        except Exception:
            pass

        return jsonify({"error": "Address lookup unavailable for these coordinates"}), 404

    @app.route("/about")
    def about():
        return render_template("about.html")

    @app.route("/contact", methods=["GET", "POST"])
    def contact():
        form_data = {"name": "", "contact_info": "", "subject": "", "message": ""}
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            contact_info = request.form.get("contact_info", "").strip()
            subject = request.form.get("subject", "").strip()
            message = request.form.get("message", "").strip()
            form_data = {
                "name": name,
                "contact_info": contact_info,
                "subject": subject,
                "message": message,
            }
            if len(name) < 2 or len(contact_info) < 5 or len(message) < 10:
                flash(
                    "Please enter your name, phone or email, and a message of at least 10 characters.",
                    "error",
                )
            else:
                flash(
                    f"Thank you, {name}. Your inquiry has been received by the Garm Auto Sewa dispatch desk.",
                    "success",
                )
                return redirect(url_for("contact"))
        return render_template("contact.html", form_data=form_data)

    # ------------------------------------------------------------------
    # Authentication Routes
    # ------------------------------------------------------------------

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if current_user.is_authenticated:
            if current_user.is_admin:
                return redirect(url_for("admin_dashboard"))
            if current_user.is_driver:
                return redirect(url_for("driver_dashboard"))
            return redirect(url_for("dashboard"))

        form_data = {"full_name": "", "email": "", "mobile": "", "address": ""}
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            mobile = _normalize_mobile(request.form.get("mobile", ""))
            address = request.form.get("address", "").strip()
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")

            form_data = {
                "full_name": full_name,
                "email": email,
                "mobile": mobile,
                "address": address,
            }

            errors: list[str] = []
            if len(full_name) < 2:
                errors.append("Full name must be at least 2 characters.")
            if not EMAIL_RE.match(email):
                errors.append("Please enter a valid email address.")
            if not re.match(r"^\d{7,15}$", mobile):
                errors.append("Please enter a valid mobile number (7 to 15 digits).")
            if len(address) < 3:
                errors.append("Please enter your address.")
            if len(password) < 6:
                errors.append("Password must be at least 6 characters long.")
            if password != confirm_password:
                errors.append("Password and confirm password do not match.")

            if not errors:
                if User.query.filter(func.lower(User.email) == email).first():
                    errors.append("An account with this email address already exists.")
                if User.query.filter_by(mobile=mobile).first():
                    errors.append("An account with this mobile number already exists.")

            if errors:
                for err in errors:
                    flash(err, "error")
            else:
                user = User(
                    full_name=full_name,
                    email=email,
                    mobile=mobile,
                    address=address,
                    role="customer",
                )
                user.set_password(password)
                db.session.add(user)
                db.session.commit()
                flash(
                    "Customer registration successful! Please log in with your email or mobile number.",
                    "success",
                )
                return redirect(url_for("login"))

        return render_template("register.html", form_data=form_data)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            if current_user.is_admin:
                return redirect(url_for("admin_dashboard"))
            if current_user.is_driver:
                return redirect(url_for("driver_dashboard"))
            return redirect(url_for("dashboard"))

        identifier_val = ""
        if request.method == "POST":
            identifier = request.form.get("identifier", "").strip()
            password = request.form.get("password", "")
            identifier_val = identifier

            if not identifier or not password:
                flash("Please enter your email or mobile number and password.", "error")
                return render_template("login.html", identifier=identifier_val)

            normalized_mobile = _normalize_mobile(identifier)
            user = User.query.filter(
                db.or_(
                    func.lower(User.email) == identifier.lower(),
                    User.mobile == normalized_mobile,
                )
            ).first()

            if not user or not user.check_password(password):
                flash("Invalid email/mobile number or password.", "error")
                return render_template("login.html", identifier=identifier_val)

            login_user(user)
            flash(f"Welcome back, {user.full_name}!", "success")

            next_url = request.args.get("next") or request.form.get("next")
            if user.is_admin:
                return redirect(url_for("admin_dashboard"))
            if user.is_driver:
                if _is_safe_next_url(next_url) and next_url.startswith(("/driver", "/bookings")):
                    return redirect(next_url)
                return redirect(url_for("driver_dashboard"))
            if _is_safe_next_url(next_url) and not next_url.startswith(("/admin", "/driver")):
                return redirect(next_url)
            return redirect(url_for("dashboard"))

        return render_template("login.html", identifier=identifier_val)

    def _parse_driver_service_location(form_obj) -> dict:
        serves_all_nepal = form_obj.get("serves_all_nepal") == "on"
        prov_id = form_obj.get("service_province_id", "").strip()
        dist_id = form_obj.get("service_district_id", "").strip()
        ll_id = form_obj.get("service_local_level_id", "").strip()
        area = form_obj.get("service_area", "").strip()

        prov_name = None
        dist_name = None
        ll_name = None
        if prov_id.isdigit() and int(prov_id) in PROVINCES_BY_ID:
            prov_obj = PROVINCES_BY_ID[int(prov_id)]
            prov_name = prov_obj["name_en"]
            if dist_id.isdigit() and int(dist_id) in DISTRICTS_BY_ID:
                dist_obj = DISTRICTS_BY_ID[int(dist_id)]
                if dist_obj["province_id"] == prov_obj["id"]:
                    dist_name = dist_obj["name_en"]
                    if ll_id.isdigit() and int(ll_id) in LOCAL_LEVELS_BY_ID:
                        ll_obj = LOCAL_LEVELS_BY_ID[int(ll_id)]
                        if ll_obj["district_id"] == dist_obj["id"]:
                            ll_name = ll_obj["full_name_en"]

        return {
            "serves_all_nepal": serves_all_nepal,
            "service_province": prov_name,
            "service_district": dist_name,
            "service_local_level": ll_name,
            "service_area": area or None,
        }

    @app.route("/driver/register", methods=["GET", "POST"])
    def driver_register():
        if current_user.is_authenticated:
            if current_user.is_driver:
                return redirect(url_for("driver_dashboard"))
            if current_user.is_admin:
                return redirect(url_for("admin_dashboard"))
            return redirect(url_for("dashboard"))

        form_data = {
            "full_name": "",
            "email": "",
            "mobile": "",
            "address": "",
            "license_number": "",
            "vehicle_name": "",
            "vehicle_category": VEHICLE_CATEGORIES[0],
            "vehicle_plate": "",
            "passenger_capacity": "4",
            "transmission": "Manual",
            "fuel_type": "Petrol",
            "service_province_id": "",
            "service_district_id": "",
            "service_local_level_id": "",
            "service_area": "",
            "serves_all_nepal": False,
        }

        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            mobile = _normalize_mobile(request.form.get("mobile", ""))
            address = request.form.get("address", "").strip()
            license_number = request.form.get("license_number", "").strip().upper()
            vehicle_name = request.form.get("vehicle_name", "").strip()
            vehicle_category = request.form.get("vehicle_category", "").strip()
            vehicle_plate = request.form.get("vehicle_plate", "").strip().upper()
            capacity_raw = request.form.get("passenger_capacity", "").strip()
            transmission = request.form.get("transmission", "Manual").strip()
            fuel_type = request.form.get("fuel_type", "Petrol").strip()
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")

            loc_parsed = _parse_driver_service_location(request.form)

            form_data = {
                "full_name": full_name,
                "email": email,
                "mobile": mobile,
                "address": address,
                "license_number": license_number,
                "vehicle_name": vehicle_name,
                "vehicle_category": vehicle_category,
                "vehicle_plate": vehicle_plate,
                "passenger_capacity": capacity_raw,
                "transmission": transmission,
                "fuel_type": fuel_type,
                "service_province_id": request.form.get("service_province_id", "").strip(),
                "service_district_id": request.form.get("service_district_id", "").strip(),
                "service_local_level_id": request.form.get("service_local_level_id", "").strip(),
                "service_area": request.form.get("service_area", "").strip(),
                "serves_all_nepal": loc_parsed["serves_all_nepal"],
            }

            errors: list[str] = []
            if len(full_name) < 2:
                errors.append("Full name must be at least 2 characters.")
            if not EMAIL_RE.match(email):
                errors.append("Please enter a valid email address.")
            if not re.match(r"^\d{7,15}$", mobile):
                errors.append("Please enter a valid mobile number (7 to 15 digits).")
            if len(address) < 3:
                errors.append("Please enter your home or base address.")
            if len(license_number) < 4:
                errors.append("Please enter a valid driving license number.")
            if len(vehicle_name) < 2:
                errors.append("Please enter your vehicle model or name.")
            if vehicle_category not in VEHICLE_CATEGORIES:
                errors.append("Please select a valid vehicle category.")
            if len(vehicle_plate) < 3:
                errors.append("Please enter your vehicle plate number.")

            capacity = None
            if capacity_raw.isdigit() and 1 <= int(capacity_raw) <= 80:
                capacity = int(capacity_raw)
            else:
                errors.append("Passenger capacity must be a whole number between 1 and 80.")

            if not (
                loc_parsed["serves_all_nepal"]
                or loc_parsed["service_province"]
                or loc_parsed["service_area"]
            ):
                errors.append(
                    "Please specify your service location (All Nepal, a Province/District, or a Service Area)."
                )
            if len(password) < 6:
                errors.append("Password must be at least 6 characters long.")
            if password != confirm_password:
                errors.append("Password and confirm password do not match.")

            if not errors:
                if User.query.filter(func.lower(User.email) == email).first():
                    errors.append("An account with this email address already exists.")
                if User.query.filter_by(mobile=mobile).first():
                    errors.append("An account with this mobile number already exists.")

            if errors:
                for err in errors:
                    flash(err, "error")
            else:
                driver_user = User(
                    full_name=full_name,
                    email=email,
                    mobile=mobile,
                    address=address,
                    role="driver",
                )
                driver_user.set_password(password)
                db.session.add(driver_user)
                db.session.flush()

                profile = DriverProfile(
                    user_id=driver_user.id,
                    license_number=license_number,
                    vehicle_name=vehicle_name,
                    vehicle_category=vehicle_category,
                    vehicle_plate=vehicle_plate,
                    passenger_capacity=capacity,
                    transmission=transmission or "Manual",
                    fuel_type=fuel_type or "Petrol",
                    service_province=loc_parsed["service_province"],
                    service_district=loc_parsed["service_district"],
                    service_local_level=loc_parsed["service_local_level"],
                    service_area=loc_parsed["service_area"],
                    serves_all_nepal=loc_parsed["serves_all_nepal"],
                    is_online=False,
                    approval_status="Pending",
                )
                db.session.add(profile)
                db.session.commit()
                flash(
                    "Driver registration submitted! Please sign in. An administrator will approve your account before you can accept rides.",
                    "success",
                )
                return redirect(url_for("driver_login"))

        return render_template(
            "driver/register.html",
            form_data=form_data,
            nepal_locations=get_compact_locations_payload(),
            transmissions=DRIVER_TRANSMISSIONS,
            fuels=DRIVER_FUELS,
        )

    @app.route("/driver/login", methods=["GET", "POST"])
    def driver_login():
        if current_user.is_authenticated:
            if current_user.is_driver:
                return redirect(url_for("driver_dashboard"))
            if current_user.is_admin:
                return redirect(url_for("admin_dashboard"))
            flash(
                "You are logged in as a Customer. Log out first to sign into a Driver account.",
                "warning",
            )
            return redirect(url_for("dashboard"))

        identifier_val = ""
        if request.method == "POST":
            identifier = request.form.get("identifier", "").strip()
            password = request.form.get("password", "")
            identifier_val = identifier

            if not identifier or not password:
                flash("Please enter your email or mobile number and password.", "error")
                return render_template("driver/login.html", identifier=identifier_val)

            normalized_mobile = _normalize_mobile(identifier)
            user = User.query.filter(
                db.or_(
                    func.lower(User.email) == identifier.lower(),
                    User.mobile == normalized_mobile,
                )
            ).first()

            if not user or not user.check_password(password):
                flash("Invalid email/mobile number or password.", "error")
                return render_template("driver/login.html", identifier=identifier_val)

            if not user.is_driver:
                flash(
                    "This portal is exclusively for Driver accounts. Please use the main Sign In page.",
                    "error",
                )
                return redirect(url_for("login"))

            login_user(user)
            flash(f"Welcome back, {user.full_name}!", "success")
            return redirect(url_for("driver_dashboard"))

        return render_template("driver/login.html", identifier=identifier_val)

    @app.route("/logout", methods=["GET", "POST"])
    def logout():
        if current_user.is_authenticated:
            logout_user()
            flash("You have been logged out successfully.", "success")
        return redirect(url_for("home"))

    # ------------------------------------------------------------------
    # Customer Protected Routes
    # ------------------------------------------------------------------

    @app.route("/dashboard")
    @customer_required
    def dashboard():
        all_bookings = (
            Booking.query.filter_by(user_id=current_user.id)
            .order_by(Booking.created_at.desc())
            .all()
        )
        stats = {
            "total": len(all_bookings),
            "pending": sum(1 for b in all_bookings if b.status == "Pending"),
            "approved": sum(
                1 for b in all_bookings if b.status in ("Approved", "Confirmed", "Accepted", "Arrived", "Started")
            ),
        }
        recent_bookings = all_bookings[:5]
        return render_template(
            "dashboard.html",
            stats=stats,
            recent_bookings=recent_bookings,
        )

    @app.route("/my-bookings")
    @customer_required
    def my_bookings():
        status_filter = request.args.get("status", "All").strip()
        query = Booking.query.filter_by(user_id=current_user.id)
        if status_filter in BOOKING_STATUSES:
            query = query.filter_by(status=status_filter)

        bookings = query.order_by(Booking.created_at.desc()).all()
        return render_template(
            "my_bookings.html",
            bookings=bookings,
            status_filter=status_filter,
            statuses=BOOKING_STATUSES,
        )

    @app.route("/bookings/<int:booking_id>")
    @login_required
    def booking_detail(booking_id: int):
        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)

        is_owner = current_user.is_customer and booking.user_id == current_user.id
        is_assigned_driver = current_user.is_driver and booking.driver_id == current_user.id
        pending_dispatch = None
        if current_user.is_driver and not is_assigned_driver:
            pending_dispatch = BookingDispatch.query.filter_by(
                booking_id=booking.id, driver_id=current_user.id
            ).first()
            if not pending_dispatch or pending_dispatch.status != "Pending" or booking.driver_id is not None:
                pending_dispatch = None

        if not (is_owner or current_user.is_admin or is_assigned_driver or pending_dispatch):
            abort(403)

        can_cancel = (
            is_owner
            and booking.status in ("Pending", "No Drivers Available", "Approved", "Confirmed", "Accepted")
            and booking.pickup_date >= date.today()
        )
        return render_template(
            "booking_detail.html",
            booking=booking,
            can_cancel=can_cancel,
            is_assigned_driver=is_assigned_driver,
            is_pending_dispatch_driver=bool(pending_dispatch),
        )

    @app.route("/bookings/<int:booking_id>/cancel", methods=["POST"])
    @customer_required
    def cancel_booking(booking_id: int):
        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)
        if booking.user_id != current_user.id:
            abort(403)

        if booking.status not in ("Pending", "No Drivers Available", "Approved", "Confirmed", "Accepted"):
            flash(
                f"Booking {booking.booking_reference} cannot be cancelled because its status is {booking.status}.",
                "warning",
            )
            return redirect(url_for("booking_detail", booking_id=booking.id))

        if booking.pickup_date < date.today():
            flash("Past-date bookings cannot be cancelled.", "warning")
            return redirect(url_for("booking_detail", booking_id=booking.id))

        booking.status = "Cancelled"
        BookingDispatch.query.filter_by(booking_id=booking.id, status="Pending").update(
            {"status": "Closed", "responded_at": datetime.utcnow()}
        )
        db.session.commit()
        flash(
            f"Booking {booking.booking_reference} has been cancelled.",
            "success",
        )
        return redirect(url_for("my_bookings"))

    # ------------------------------------------------------------------
    # Driver Protected Routes
    # ------------------------------------------------------------------

    @app.route("/driver/dashboard")
    @driver_required
    def driver_dashboard():
        profile = current_user.driver_profile
        pending_dispatches = (
            BookingDispatch.query.join(Booking, BookingDispatch.booking_id == Booking.id)
            .filter(
                BookingDispatch.driver_id == current_user.id,
                BookingDispatch.status == "Pending",
                Booking.driver_id.is_(None),
                Booking.status == "Pending",
            )
            .order_by(BookingDispatch.created_at.desc())
            .all()
        )
        active_rides = (
            Booking.query.filter(
                Booking.driver_id == current_user.id,
                Booking.status.in_(("Accepted", "Approved", "Arrived", "Started")),
            )
            .order_by(Booking.pickup_date.asc(), Booking.created_at.desc())
            .all()
        )
        completed_rides = (
            Booking.query.filter(
                Booking.driver_id == current_user.id,
                Booking.status == "Completed",
            )
            .order_by(Booking.created_at.desc())
            .all()
        )
        return render_template(
            "driver/dashboard.html",
            profile=profile,
            pending_dispatches=pending_dispatches,
            active_rides=active_rides,
            completed_rides=completed_rides,
        )

    @app.route("/driver/availability", methods=["POST"])
    @driver_required
    def driver_toggle_availability():
        profile = current_user.driver_profile
        if not profile:
            abort(404)

        desired = request.form.get("availability", "").strip().lower()
        if profile.approval_status != "Approved":
            profile.is_online = False
            db.session.commit()
            flash(
                "Your driver registration must be approved by an administrator before you can go Online.",
                "warning",
            )
            return redirect(url_for("driver_dashboard"))

        if desired == "online":
            profile.is_online = True
        elif desired == "offline":
            profile.is_online = False
        else:
            profile.is_online = not profile.is_online

        db.session.commit()
        state_label = "Online" if profile.is_online else "Offline"
        flash(f"Your driver availability is now set to {state_label}.", "success")
        return redirect(url_for("driver_dashboard"))

    @app.route("/driver/profile", methods=["GET", "POST"])
    @driver_required
    def driver_profile():
        profile = current_user.driver_profile
        if not profile:
            abort(404)

        prov_id_val = ""
        dist_id_val = ""
        ll_id_val = ""
        if profile.service_province:
            for p in PROVINCES:
                if p["name_en"] == profile.service_province:
                    prov_id_val = str(p["id"])
                    break
        if profile.service_district:
            for d in DISTRICTS:
                if d["name_en"] == profile.service_district:
                    dist_id_val = str(d["id"])
                    break
        if profile.service_local_level:
            for ll in LOCAL_LEVELS:
                if ll["full_name_en"] == profile.service_local_level:
                    ll_id_val = str(ll["id"])
                    break

        form_data = {
            "full_name": current_user.full_name,
            "mobile": current_user.mobile,
            "address": current_user.address,
            "license_number": profile.license_number,
            "vehicle_name": profile.vehicle_name,
            "vehicle_category": profile.vehicle_category,
            "vehicle_plate": profile.vehicle_plate,
            "passenger_capacity": str(profile.passenger_capacity),
            "transmission": profile.transmission,
            "fuel_type": profile.fuel_type,
            "service_province_id": prov_id_val,
            "service_district_id": dist_id_val,
            "service_local_level_id": ll_id_val,
            "service_area": profile.service_area or "",
            "serves_all_nepal": profile.serves_all_nepal,
        }

        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            mobile = _normalize_mobile(request.form.get("mobile", ""))
            address = request.form.get("address", "").strip()
            license_number = request.form.get("license_number", "").strip().upper()
            vehicle_name = request.form.get("vehicle_name", "").strip()
            vehicle_category = request.form.get("vehicle_category", "").strip()
            vehicle_plate = request.form.get("vehicle_plate", "").strip().upper()
            capacity_raw = request.form.get("passenger_capacity", "").strip()
            transmission = request.form.get("transmission", "Manual").strip()
            fuel_type = request.form.get("fuel_type", "Petrol").strip()
            loc_parsed = _parse_driver_service_location(request.form)

            form_data = {
                "full_name": full_name,
                "mobile": mobile,
                "address": address,
                "license_number": license_number,
                "vehicle_name": vehicle_name,
                "vehicle_category": vehicle_category,
                "vehicle_plate": vehicle_plate,
                "passenger_capacity": capacity_raw,
                "transmission": transmission,
                "fuel_type": fuel_type,
                "service_province_id": request.form.get("service_province_id", "").strip(),
                "service_district_id": request.form.get("service_district_id", "").strip(),
                "service_local_level_id": request.form.get("service_local_level_id", "").strip(),
                "service_area": request.form.get("service_area", "").strip(),
                "serves_all_nepal": loc_parsed["serves_all_nepal"],
            }

            errors: list[str] = []
            if len(full_name) < 2:
                errors.append("Full name must be at least 2 characters.")
            if not re.match(r"^\d{7,15}$", mobile):
                errors.append("Please enter a valid mobile number (7 to 15 digits).")
            if len(address) < 3:
                errors.append("Please enter your address.")
            if len(license_number) < 4:
                errors.append("Please enter a valid driving license number.")
            if len(vehicle_name) < 2:
                errors.append("Please enter your vehicle model or name.")
            if vehicle_category not in VEHICLE_CATEGORIES:
                errors.append("Please select a valid vehicle category.")
            if len(vehicle_plate) < 3:
                errors.append("Please enter your vehicle plate number.")

            capacity = None
            if capacity_raw.isdigit() and 1 <= int(capacity_raw) <= 80:
                capacity = int(capacity_raw)
            else:
                errors.append("Passenger capacity must be between 1 and 80.")

            if not (
                loc_parsed["serves_all_nepal"]
                or loc_parsed["service_province"]
                or loc_parsed["service_area"]
            ):
                errors.append(
                    "Please specify your service location (All Nepal, Province/District, or Service Area)."
                )

            existing_mobile = User.query.filter(
                User.mobile == mobile, User.id != current_user.id
            ).first()
            if existing_mobile:
                errors.append("Another account already uses this mobile number.")

            if errors:
                for err in errors:
                    flash(err, "error")
            else:
                current_user.full_name = full_name
                current_user.mobile = mobile
                current_user.address = address
                profile.license_number = license_number
                profile.vehicle_name = vehicle_name
                profile.vehicle_category = vehicle_category
                profile.vehicle_plate = vehicle_plate
                profile.passenger_capacity = capacity
                profile.transmission = transmission or "Manual"
                profile.fuel_type = fuel_type or "Petrol"
                profile.service_province = loc_parsed["service_province"]
                profile.service_district = loc_parsed["service_district"]
                profile.service_local_level = loc_parsed["service_local_level"]
                profile.service_area = loc_parsed["service_area"]
                profile.serves_all_nepal = loc_parsed["serves_all_nepal"]
                db.session.commit()
                flash("Driver profile and vehicle details updated.", "success")
                return redirect(url_for("driver_profile"))

        return render_template(
            "driver/profile.html",
            profile=profile,
            form_data=form_data,
            nepal_locations=get_compact_locations_payload(),
            transmissions=DRIVER_TRANSMISSIONS,
            fuels=DRIVER_FUELS,
        )

    @app.route("/driver/requests/<int:booking_id>/accept", methods=["POST"])
    @driver_required
    def driver_accept_request(booking_id: int):
        profile = current_user.driver_profile
        if not profile or profile.approval_status != "Approved":
            flash("Your driver account must be approved by an administrator before accepting rides.", "error")
            return redirect(url_for("driver_dashboard"))

        if not profile.is_online:
            flash("Please set your availability to Online before accepting ride requests.", "warning")
            return redirect(url_for("driver_dashboard"))

        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)

        dispatch = BookingDispatch.query.filter_by(
            booking_id=booking.id, driver_id=current_user.id
        ).first()
        if not dispatch or dispatch.status != "Pending":
            flash("This ride request is not available in your active queue.", "warning")
            return redirect(url_for("driver_dashboard"))

        if _driver_has_date_conflict(
            current_user.id, booking.pickup_date, booking.return_date, exclude_booking_id=booking.id
        ):
            flash("You already have another active ride scheduled on these dates.", "error")
            return redirect(url_for("driver_dashboard"))

        now = datetime.utcnow()
        # Atomic compare-and-swap update so only the first eligible driver wins the booking
        result = db.session.execute(
            text(
                "UPDATE bookings SET driver_id = :driver_id, status = 'Accepted', "
                "driver_assigned_at = :now "
                "WHERE id = :booking_id AND driver_id IS NULL "
                "AND status IN ('Pending', 'No Drivers Available')"
            ),
            {"driver_id": current_user.id, "now": now, "booking_id": booking.id},
        )
        if result.rowcount != 1:
            dispatch.status = "Closed"
            dispatch.responded_at = now
            db.session.commit()
            flash(
                "This booking has already been accepted by another driver or is no longer open.",
                "warning",
            )
            return redirect(url_for("driver_dashboard"))

        dispatch.status = "Accepted"
        dispatch.responded_at = now
        BookingDispatch.query.filter(
            BookingDispatch.booking_id == booking.id,
            BookingDispatch.driver_id != current_user.id,
            BookingDispatch.status == "Pending",
        ).update({"status": "Closed", "responded_at": now})
        db.session.commit()
        db.session.refresh(booking)

        flash(
            f"Ride {booking.booking_reference} accepted! Customer contact info is now visible in your Active Rides.",
            "success",
        )
        return redirect(url_for("driver_dashboard"))

    @app.route("/driver/requests/<int:booking_id>/reject", methods=["POST"])
    @driver_required
    def driver_reject_request(booking_id: int):
        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)

        dispatch = BookingDispatch.query.filter_by(
            booking_id=booking.id, driver_id=current_user.id
        ).first()
        if not dispatch or dispatch.status != "Pending":
            flash("This ride request is no longer pending for your account.", "warning")
            return redirect(url_for("driver_dashboard"))

        now = datetime.utcnow()
        dispatch.status = "Rejected"
        dispatch.responded_at = now

        remaining_pending = BookingDispatch.query.filter(
            BookingDispatch.booking_id == booking.id,
            BookingDispatch.id != dispatch.id,
            BookingDispatch.status == "Pending",
        ).count()
        if remaining_pending == 0 and booking.driver_id is None and booking.status == "Pending":
            booking.status = "No Drivers Available"

        db.session.commit()
        flash(f"Ride request {booking.booking_reference} declined.", "warning")
        return redirect(url_for("driver_dashboard"))

    @app.route("/driver/rides/<int:booking_id>/status", methods=["POST"])
    @driver_required
    def driver_update_ride_status(booking_id: int):
        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)
        if booking.driver_id != current_user.id:
            abort(403)

        next_status = request.form.get("status", "").strip()
        allowed_transitions = {
            "Accepted": {"Arrived", "Started", "Completed"},
            "Approved": {"Arrived", "Started", "Completed"},
            "Arrived": {"Started", "Completed"},
            "Started": {"Completed"},
        }
        allowed = allowed_transitions.get(booking.status, set())
        if next_status not in allowed:
            flash(
                f"Cannot change ride status from '{booking.status}' to '{next_status}'.",
                "warning",
            )
            return redirect(url_for("driver_dashboard"))

        booking.status = next_status
        db.session.commit()
        flash(
            f"Ride {booking.booking_reference} status updated to {next_status}.",
            "success",
        )
        return redirect(url_for("driver_dashboard"))

    # ------------------------------------------------------------------
    # Administrator Routes
    # ------------------------------------------------------------------

    def _query_filtered_bookings():
        status_filter = request.args.get("status", "All").strip()
        date_filter = request.args.get("date", "").strip()
        location_filter = request.args.get("location", "").strip()

        query = Booking.query

        if status_filter in BOOKING_STATUSES:
            if status_filter == "Approved":
                query = query.filter(Booking.status.in_(("Approved", "Confirmed")))
            else:
                query = query.filter_by(status=status_filter)
        else:
            status_filter = "All"

        if date_filter:
            try:
                target_dt = date.fromisoformat(date_filter)
                query = query.filter(
                    db.or_(
                        db.and_(
                            Booking.pickup_date <= target_dt,
                            Booking.return_date >= target_dt,
                        ),
                        func.date(Booking.created_at) == target_dt.isoformat(),
                    )
                )
            except ValueError:
                flash("Please enter a valid date for booking filtering.", "warning")
                date_filter = ""

        if location_filter:
            like = f"%{location_filter}%"
            query = query.filter(
                db.or_(
                    Booking.pickup_location.ilike(like),
                    Booking.destination.ilike(like),
                    Booking.pickup_province.ilike(like),
                    Booking.pickup_district.ilike(like),
                    Booking.pickup_local_level.ilike(like),
                    Booking.pickup_tole.ilike(like),
                    Booking.destination_province.ilike(like),
                    Booking.destination_district.ilike(like),
                    Booking.destination_local_level.ilike(like),
                    Booking.destination_tole.ilike(like),
                )
            )

        bookings = query.order_by(Booking.created_at.desc()).all()
        return bookings, {
            "status": status_filter,
            "date": date_filter,
            "location": location_filter,
        }

    @app.route("/admin")
    @admin_required
    def admin_dashboard():
        total_customers = User.query.filter_by(role="customer").count()
        total_drivers = User.query.filter_by(role="driver").count()
        pending_drivers_count = DriverProfile.query.filter_by(approval_status="Pending").count()
        online_drivers_count = DriverProfile.query.filter_by(
            approval_status="Approved", is_online=True
        ).count()
        total_vehicles = Vehicle.query.count()
        active_vehicles = Vehicle.query.filter_by(is_active=True).count()
        total_bookings = Booking.query.count()
        pending_requests = Booking.query.filter_by(status="Pending").count()
        approved_bookings = Booking.query.filter(
            Booking.status.in_(RIDE_ACTIVE_STATUSES)
        ).count()
        completed_bookings = Booking.query.filter_by(status="Completed").count()
        cancelled_bookings = Booking.query.filter_by(status="Cancelled").count()

        all_bookings, booking_filters = _query_filtered_bookings()
        customers = (
            User.query.filter_by(role="customer")
            .order_by(User.created_at.desc())
            .all()
        )
        drivers = (
            User.query.filter_by(role="driver")
            .join(DriverProfile, DriverProfile.user_id == User.id)
            .order_by(User.created_at.desc())
            .all()
        )
        approved_drivers = [
            d for d in drivers if d.driver_profile and d.driver_profile.approval_status == "Approved"
        ]

        return render_template(
            "admin/dashboard.html",
            stats={
                "total_customers": total_customers,
                "total_drivers": total_drivers,
                "pending_drivers": pending_drivers_count,
                "online_drivers": online_drivers_count,
                "total_vehicles": total_vehicles,
                "active_vehicles": active_vehicles,
                "total_bookings": total_bookings,
                "pending_requests": pending_requests,
                "approved_bookings": approved_bookings,
                "completed_bookings": completed_bookings,
                "cancelled_bookings": cancelled_bookings,
            },
            bookings=all_bookings,
            booking_filters=booking_filters,
            statuses=BOOKING_STATUSES,
            customers=customers,
            drivers=drivers,
            approved_drivers=approved_drivers,
        )

    @app.route("/admin/vehicles")
    @admin_required
    def admin_vehicles():
        vehicles_list = Vehicle.query.order_by(Vehicle.id.desc()).all()
        return render_template("admin/vehicles.html", vehicles=vehicles_list)

    def _process_vehicle_form(vehicle: Vehicle | None = None):
        is_edit = vehicle is not None
        image_choices = _available_image_choices(app.config["UPLOAD_FOLDER"])

        form_data = {
            "name": vehicle.name if vehicle else "",
            "category": vehicle.category if vehicle else VEHICLE_CATEGORIES[0],
            "passenger_capacity": str(vehicle.passenger_capacity) if vehicle else "4",
            "price_per_day": f"{vehicle.price_per_day:.0f}" if vehicle else "4500",
            "transmission": vehicle.transmission if vehicle else "Manual",
            "fuel_type": vehicle.fuel_type if vehicle else "Petrol",
            "plate_number": vehicle.plate_number if vehicle else "",
            "description": vehicle.description if vehicle else "",
            "image_filename": vehicle.image_filename if vehicle else (image_choices[0] if image_choices else "car_sedan.jpg"),
            "is_active": vehicle.is_active if vehicle else True,
        }

        if request.method == "POST":
            name = request.form.get("name", "").strip()
            category = request.form.get("category", "").strip()
            capacity_raw = request.form.get("passenger_capacity", "").strip()
            price_raw = request.form.get("price_per_day", "").strip()
            transmission = request.form.get("transmission", "").strip()
            fuel_type = request.form.get("fuel_type", "").strip()
            plate_number = request.form.get("plate_number", "").strip().upper()
            description = request.form.get("description", "").strip()
            selected_image = request.form.get("image_filename", "").strip()
            is_active = request.form.get("is_active") == "on"

            form_data = {
                "name": name,
                "category": category,
                "passenger_capacity": capacity_raw,
                "price_per_day": price_raw,
                "transmission": transmission,
                "fuel_type": fuel_type,
                "plate_number": plate_number,
                "description": description,
                "image_filename": selected_image,
                "is_active": is_active,
            }

            errors: list[str] = []
            if len(name) < 2:
                errors.append("Vehicle name must be at least 2 characters.")
            if category not in VEHICLE_CATEGORIES:
                errors.append("Please select a valid vehicle category.")

            capacity = None
            try:
                capacity = int(capacity_raw)
                if capacity < 1 or capacity > 80:
                    errors.append("Passenger capacity must be between 1 and 80.")
            except ValueError:
                errors.append("Passenger capacity must be a whole number.")

            price = None
            try:
                price = float(price_raw)
                if price <= 0:
                    errors.append("Daily rental price must be greater than zero.")
            except ValueError:
                errors.append("Daily rental price must be a valid number.")

            if not transmission:
                errors.append("Please enter transmission type.")
            if not fuel_type:
                errors.append("Please enter fuel type.")
            if len(plate_number) < 3:
                errors.append("Please enter a valid vehicle plate number.")
            if len(description) < 10:
                errors.append("Description must be at least 10 characters.")

            plate_query = Vehicle.query.filter(
                func.upper(Vehicle.plate_number) == plate_number
            )
            if is_edit:
                plate_query = plate_query.filter(Vehicle.id != vehicle.id)
            if plate_query.first():
                errors.append("Another vehicle with this plate number already exists.")

            final_image = selected_image if selected_image in image_choices else "car_sedan.jpg"
            uploaded = request.files.get("image_upload")
            if uploaded and uploaded.filename:
                filename = secure_filename(uploaded.filename)
                ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
                if ext not in app.config["ALLOWED_IMAGE_EXTENSIONS"]:
                    errors.append("Uploaded image must be JPG, PNG, WEBP, or SVG.")
                elif not errors:
                    unique_name = f"upload_{secrets.token_hex(4)}_{filename}"
                    uploaded.save(os.path.join(app.config["UPLOAD_FOLDER"], unique_name))
                    final_image = unique_name

            if errors:
                for err in errors:
                    flash(err, "error")
            else:
                if is_edit:
                    vehicle.name = name
                    vehicle.category = category
                    vehicle.passenger_capacity = capacity
                    vehicle.price_per_day = round(price, 2)
                    vehicle.transmission = transmission
                    vehicle.fuel_type = fuel_type
                    vehicle.plate_number = plate_number
                    vehicle.description = description
                    vehicle.image_filename = final_image
                    vehicle.is_active = is_active
                    db.session.commit()
                    flash(f"Vehicle '{vehicle.name}' updated successfully.", "success")
                else:
                    new_vehicle = Vehicle(
                        name=name,
                        category=category,
                        passenger_capacity=capacity,
                        price_per_day=round(price, 2),
                        transmission=transmission,
                        fuel_type=fuel_type,
                        plate_number=plate_number,
                        description=description,
                        image_filename=final_image,
                        is_active=is_active,
                    )
                    db.session.add(new_vehicle)
                    db.session.commit()
                    flash(f"Vehicle '{new_vehicle.name}' added to fleet.", "success")
                return redirect(url_for("admin_vehicles"))

        return render_template(
            "admin/vehicle_form.html",
            is_edit=is_edit,
            vehicle=vehicle,
            form_data=form_data,
            image_choices=image_choices,
        )

    @app.route("/admin/vehicles/new", methods=["GET", "POST"])
    @admin_required
    def admin_vehicle_new():
        return _process_vehicle_form(None)

    @app.route("/admin/vehicles/<int:vehicle_id>/edit", methods=["GET", "POST"])
    @admin_required
    def admin_vehicle_edit(vehicle_id: int):
        vehicle = db.session.get(Vehicle, vehicle_id)
        if not vehicle:
            abort(404)
        return _process_vehicle_form(vehicle)

    @app.route("/admin/vehicles/<int:vehicle_id>/toggle", methods=["POST"])
    @admin_required
    def admin_vehicle_toggle(vehicle_id: int):
        vehicle = db.session.get(Vehicle, vehicle_id)
        if not vehicle:
            abort(404)
        vehicle.is_active = not vehicle.is_active
        db.session.commit()
        state_text = "available" if vehicle.is_active else "unavailable (deactivated)"
        flash(f"'{vehicle.name}' is now marked as {state_text}.", "success")
        return redirect(url_for("admin_vehicles"))

    @app.route("/admin/vehicles/<int:vehicle_id>/delete", methods=["POST"])
    @admin_required
    def admin_vehicle_delete(vehicle_id: int):
        vehicle = db.session.get(Vehicle, vehicle_id)
        if not vehicle:
            abort(404)
        if Booking.query.filter_by(vehicle_id=vehicle.id).count() > 0:
            vehicle.is_active = False
            db.session.commit()
            flash(
                f"'{vehicle.name}' has existing booking history, so it was deactivated instead of permanently deleted.",
                "warning",
            )
        else:
            name = vehicle.name
            db.session.delete(vehicle)
            db.session.commit()
            flash(f"Vehicle '{name}' deleted successfully.", "success")
        return redirect(url_for("admin_vehicles"))

    @app.route("/admin/drivers")
    @admin_required
    def admin_drivers():
        approval_filter = request.args.get("approval", "All").strip()
        query = User.query.filter_by(role="driver").join(
            DriverProfile, DriverProfile.user_id == User.id
        )
        if approval_filter in ("Pending", "Approved", "Rejected"):
            query = query.filter(DriverProfile.approval_status == approval_filter)
        else:
            approval_filter = "All"

        drivers = query.order_by(User.created_at.desc()).all()
        return render_template(
            "admin/drivers.html",
            drivers=drivers,
            approval_filter=approval_filter,
        )

    @app.route("/admin/drivers/<int:driver_user_id>/approve", methods=["POST"])
    @admin_required
    def admin_driver_approve(driver_user_id: int):
        driver_user = db.session.get(User, driver_user_id)
        if not driver_user or not driver_user.is_driver or not driver_user.driver_profile:
            abort(404)
        driver_user.driver_profile.approval_status = "Approved"
        db.session.commit()
        flash(
            f"Driver '{driver_user.full_name}' has been Approved and can now go Online.",
            "success",
        )
        next_url = request.form.get("next", "").strip()
        if _is_safe_next_url(next_url):
            return redirect(next_url)
        return redirect(url_for("admin_drivers"))

    @app.route("/admin/drivers/<int:driver_user_id>/reject", methods=["POST"])
    @admin_required
    def admin_driver_reject(driver_user_id: int):
        driver_user = db.session.get(User, driver_user_id)
        if not driver_user or not driver_user.is_driver or not driver_user.driver_profile:
            abort(404)
        driver_user.driver_profile.approval_status = "Rejected"
        driver_user.driver_profile.is_online = False
        db.session.commit()
        flash(
            f"Driver '{driver_user.full_name}' has been marked as Rejected.",
            "warning",
        )
        next_url = request.form.get("next", "").strip()
        if _is_safe_next_url(next_url):
            return redirect(next_url)
        return redirect(url_for("admin_drivers"))

    @app.route("/admin/bookings")
    @admin_required
    def admin_bookings():
        bookings, booking_filters = _query_filtered_bookings()
        approved_drivers = (
            User.query.filter_by(role="driver")
            .join(DriverProfile, DriverProfile.user_id == User.id)
            .filter(DriverProfile.approval_status == "Approved")
            .order_by(User.full_name.asc())
            .all()
        )
        return render_template(
            "admin/bookings.html",
            bookings=bookings,
            status_filter=booking_filters["status"],
            booking_filters=booking_filters,
            statuses=BOOKING_STATUSES,
            approved_drivers=approved_drivers,
        )

    def _admin_redirect_target():
        next_url = request.form.get("next", "").strip()
        if _is_safe_next_url(next_url):
            return next_url
        return url_for("admin_bookings")

    @app.route("/admin/bookings/<int:booking_id>/assign-driver", methods=["POST"])
    @admin_required
    def admin_booking_assign_driver(booking_id: int):
        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)
        dest = _admin_redirect_target()

        if booking.status in ("Completed", "Cancelled", "Rejected"):
            flash(
                f"Cannot assign a driver to booking {booking.booking_reference} with status '{booking.status}'.",
                "warning",
            )
            return redirect(dest)

        driver_id_raw = request.form.get("driver_id", "").strip()
        if not driver_id_raw.isdigit():
            flash("Please select a valid approved driver to assign.", "warning")
            return redirect(dest)

        driver_user = db.session.get(User, int(driver_id_raw))
        if (
            not driver_user
            or not driver_user.is_driver
            or not driver_user.driver_profile
            or driver_user.driver_profile.approval_status != "Approved"
        ):
            flash("Selected driver is not an approved driver account.", "error")
            return redirect(dest)

        if _driver_has_date_conflict(
            driver_user.id, booking.pickup_date, booking.return_date, exclude_booking_id=booking.id
        ):
            flash(
                f"Driver {driver_user.full_name} already has an overlapping active ride on these dates.",
                "error",
            )
            return redirect(dest)

        now = datetime.utcnow()
        booking.driver_id = driver_user.id
        booking.driver_assigned_at = now
        if booking.status in ("Pending", "No Drivers Available", "Approved"):
            booking.status = "Accepted"

        BookingDispatch.query.filter(
            BookingDispatch.booking_id == booking.id,
            BookingDispatch.driver_id != driver_user.id,
            BookingDispatch.status == "Pending",
        ).update({"status": "Closed", "responded_at": now})

        drv_dispatch = BookingDispatch.query.filter_by(
            booking_id=booking.id, driver_id=driver_user.id
        ).first()
        if drv_dispatch:
            drv_dispatch.status = "Accepted"
            drv_dispatch.responded_at = now
        else:
            db.session.add(
                BookingDispatch(
                    booking_id=booking.id,
                    driver_id=driver_user.id,
                    status="Accepted",
                    responded_at=now,
                )
            )

        db.session.commit()
        flash(
            f"Driver {driver_user.full_name} manually assigned to booking {booking.booking_reference}.",
            "success",
        )
        return redirect(dest)

    @app.route("/admin/bookings/<int:booking_id>/approve", methods=["POST"])
    @admin_required
    def admin_booking_approve(booking_id: int):
        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)
        dest = _admin_redirect_target()
        if booking.status != "Pending":
            flash(
                f"Booking {booking.booking_reference} cannot be approved from status '{booking.status}'.",
                "warning",
            )
            return redirect(dest)
        if not booking.vehicle.is_active:
            flash(
                f"Cannot approve {booking.booking_reference} because vehicle '{booking.vehicle.name}' is currently inactive.",
                "error",
            )
            return redirect(dest)

        conflict = _has_confirmed_conflict(
            booking.vehicle_id,
            booking.pickup_date,
            booking.return_date,
            exclude_booking_id=booking.id,
        )
        if conflict:
            flash(
                f"Date conflict detected: {booking.vehicle.name} is already booked for "
                f"{conflict.booking_reference} ({conflict.pickup_date.strftime('%b %d')} - {conflict.return_date.strftime('%b %d, %Y')}).",
                "error",
            )
            return redirect(dest)

        booking.status = "Approved"
        db.session.commit()
        flash(
            f"Booking {booking.booking_reference} for {booking.customer.full_name} has been Approved.",
            "success",
        )
        return redirect(dest)

    @app.route("/admin/bookings/<int:booking_id>/reject", methods=["POST"])
    @admin_required
    def admin_booking_reject(booking_id: int):
        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)
        dest = _admin_redirect_target()
        if booking.status not in ("Pending", "No Drivers Available"):
            flash(
                f"Booking {booking.booking_reference} cannot be rejected from status '{booking.status}'.",
                "warning",
            )
            return redirect(dest)

        booking.status = "Rejected"
        BookingDispatch.query.filter_by(booking_id=booking.id, status="Pending").update(
            {"status": "Closed", "responded_at": datetime.utcnow()}
        )
        db.session.commit()
        flash(
            f"Booking {booking.booking_reference} has been marked as Rejected.",
            "success",
        )
        return redirect(dest)

    @app.route("/admin/bookings/<int:booking_id>/complete", methods=["POST"])
    @admin_required
    def admin_booking_complete(booking_id: int):
        booking = db.session.get(Booking, booking_id)
        if not booking:
            abort(404)
        dest = _admin_redirect_target()
        if booking.status not in ("Approved", "Confirmed", "Accepted", "Arrived", "Started"):
            flash(
                "Only active or approved bookings can be marked as Completed.",
                "warning",
            )
            return redirect(dest)

        booking.status = "Completed"
        db.session.commit()
        flash(
            f"Booking {booking.booking_reference} marked as Completed.",
            "success",
        )
        return redirect(dest)

    # ------------------------------------------------------------------
    # Error Handlers
    # ------------------------------------------------------------------

    @app.errorhandler(400)
    def bad_request(err):
        return (
            render_template(
                "error.html",
                code=400,
                title="Invalid Request",
                message=getattr(err, "description", "Your request could not be processed."),
            ),
            400,
        )

    @app.errorhandler(403)
    def forbidden(_err):
        return (
            render_template(
                "error.html",
                code=403,
                title="Access Restricted",
                message="You do not have permission to view this page.",
            ),
            403,
        )

    @app.errorhandler(404)
    def not_found(_err):
        return (
            render_template(
                "error.html",
                code=404,
                title="Page Not Found",
                message="The page or vehicle record you requested could not be found.",
            ),
            404,
        )

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)


