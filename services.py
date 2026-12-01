"""Business logic for the Blood Bank & Donor Management System.

MySQL mode  -> calls the stored procedures defined in sql/01_schema_mysql.sql
SQLite mode -> runs the same rules in Python (SQLite has no stored procedures)
"""
import logging
import math
import re
from datetime import date, datetime, timedelta

from werkzeug.security import check_password_hash, generate_password_hash

import config
from db import IS_MYSQL, AppError

log = logging.getLogger("bbdms.notify")

BLOOD_GROUPS = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]
COMPONENTS = ["Whole Blood", "RBC", "Platelets", "Plasma"]
URGENCIES = ["Routine", "Emergency", "Critical"]
OPEN_STATES = ("Pending", "Partially Fulfilled")
TEST_RESULTS = ["Negative", "Positive", "Pending"]
SHELF_LIFE_DAYS = {"Whole Blood": 35, "RBC": 42, "Platelets": 5, "Plasma": 365}
DEFAULT_VOLUME_ML = {"Whole Blood": 450, "RBC": 300, "Platelets": 200, "Plasma": 250}
URGENCY_RADIUS_KM = {"Routine": 5, "Emergency": 10, "Critical": 15}


# ---------------------------------------------------------------- helpers
def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today():
    return date.today()


def hash_password(pw):
    return generate_password_hash(pw, method="pbkdf2:sha256")


def _enum(value, allowed, label):
    if value not in allowed:
        raise AppError(f"Invalid {label}.")
    return value


def _int(value, label, lo, hi):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise AppError(f"{label} must be a whole number.")
    if not lo <= n <= hi:
        raise AppError(f"{label} must be between {lo} and {hi}.")
    return n


def _coord(lat, lon, required=False):
    if lat in (None, "") and lon in (None, ""):
        if required:
            raise AppError("Location (latitude/longitude) is required.")
        return None, None
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        raise AppError("Latitude and longitude must be numbers.")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise AppError("Latitude/longitude out of range.")
    return round(lat, 7), round(lon, 7)


def _text(value, label, max_len, required=True):
    value = (value or "").strip()
    if required and not value:
        raise AppError(f"{label} is required.")
    if len(value) > max_len:
        raise AppError(f"{label} is too long (max {max_len}).")
    return value or None


def _email(value):
    value = _text(value, "Email", 150).lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", value):
        raise AppError("Enter a valid email address.")
    return value


def _phone(value):
    value = re.sub(r"[\s-]", "", value or "")
    if not re.match(r"^\+?\d{8,18}$", value):
        raise AppError("Enter a valid phone number (digits, optional leading +).")
    return value


def _password(value):
    if not value or len(value) < 6:
        raise AppError("Password must be at least 6 characters.")
    return value


def _age(dob_str):
    try:
        dob = date.fromisoformat(dob_str)
    except (TypeError, ValueError):
        raise AppError("Enter a valid date of birth.")
    t = today()
    return t.year - dob.year - ((t.month, t.day) < (dob.month, dob.day))


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def log_audit(db, action, table, user_id=None, old=None, new=None):
    db.execute(
        "INSERT INTO AUDIT_LOG (action_type, table_affected, user_id, old_values, new_values) "
        "VALUES (%s, %s, %s, %s, %s)",
        (action, table, user_id, old, new),
    )


# ------------------------------------------------------------------- auth
def authenticate(db, email, password):
    email = (email or "").strip().lower()
    bad = AppError("Invalid email or password.", 401)
    if not email or not password:
        raise bad
    u = db.one(
        "SELECT user_id, name, password_hash, role, is_active FROM SYSTEM_USER WHERE LOWER(email) = %s", (email,)
    )
    if u:
        if not u["is_active"] or not check_password_hash(u["password_hash"], password):
            raise bad
        return {"kind": "staff", "id": u["user_id"], "name": u["name"], "role": u["role"]}
    a = db.one(
        "SELECT account_type, hospital_id, donor_id, password_hash, is_active FROM PORTAL_ACCOUNT "
        "WHERE LOWER(email) = %s",
        (email,),
    )
    if not a or not a["is_active"] or not check_password_hash(a["password_hash"], password):
        raise bad
    if a["account_type"] == "HOSPITAL":
        h = db.one("SELECT hospital_name FROM HOSPITAL WHERE hospital_id = %s", (a["hospital_id"],))
        return {"kind": "hospital", "id": a["hospital_id"], "name": h["hospital_name"], "role": "HOSPITAL"}
    d = db.one("SELECT first_name, last_name FROM DONOR WHERE donor_id = %s", (a["donor_id"],))
    return {"kind": "donor", "id": a["donor_id"], "name": f"{d['first_name']} {d['last_name']}", "role": "DONOR"}


def _email_taken(db, email):
    return bool(
        db.one("SELECT 1 AS x FROM SYSTEM_USER WHERE LOWER(email) = %s", (email,))
        or db.one("SELECT 1 AS x FROM PORTAL_ACCOUNT WHERE LOWER(email) = %s", (email,))
        or db.one("SELECT 1 AS x FROM HOSPITAL WHERE LOWER(email) = %s", (email,))
    )


def register_donor(db, f):
    first = _text(f.get("first_name"), "First name", 50)
    last = _text(f.get("last_name"), "Last name", 50)
    group = _enum(f.get("blood_group"), BLOOD_GROUPS, "blood group")
    dob = f.get("dob")
    if _age(dob) < 18:
        raise AppError("Donors must be at least 18 years old.")
    phone = _phone(f.get("contact_number"))
    email = _email(f.get("email"))
    password = _password(f.get("password"))
    consent = bool(f.get("location_consent"))
    optin = bool(f.get("notification_opt_in"))
    lat, lon = _coord(f.get("latitude"), f.get("longitude"))
    if consent and lat is None:
        raise AppError("Choose your area or enter coordinates, or untick location consent.")
    if not consent:
        lat = lon = None
    if _email_taken(db, email):
        raise AppError("That email is already registered.")
    last_don = f.get("last_donation_date") or None
    if last_don:
        try:
            if date.fromisoformat(last_don) > today():
                raise AppError("Last donation date cannot be in the future.")
        except ValueError:
            raise AppError("Enter a valid last donation date.")
    db.begin()
    try:
        _, donor_id = db.execute(
            "INSERT INTO DONOR (first_name, last_name, blood_group, dob, contact_number, address, city, "
            "latitude, longitude, location_consent, notification_opt_in, last_donation_date) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (first, last, group, dob, phone, _text(f.get("address"), "Address", 255, False),
             _text(f.get("city"), "City", 100, False) or "Chattogram", lat, lon,
             int(consent), int(optin), last_don),
        )
        db.execute(
            "INSERT INTO PORTAL_ACCOUNT (email, password_hash, account_type, donor_id) VALUES (%s,%s,'DONOR',%s)",
            (email, hash_password(password), donor_id),
        )
        log_audit(db, "INSERT", "DONOR", None, None, f"donor_id={donor_id}; self-registered")
        db.commit()
    except Exception:
        db.rollback()
        raise
    return donor_id


def register_hospital(db, f):
    name = _text(f.get("hospital_name"), "Hospital name", 100)
    lic = _text(f.get("license_number"), "License number", 50)
    person = _text(f.get("contact_person"), "Contact person", 100)
    phone = _phone(f.get("phone"))
    email = _email(f.get("email"))
    password = _password(f.get("password"))
    lat, lon = _coord(f.get("latitude"), f.get("longitude"), required=True)
    if _email_taken(db, email):
        raise AppError("That email is already registered.")
    db.begin()
    try:
        _, hid = db.execute(
            "INSERT INTO HOSPITAL (hospital_name, license_number, contact_person, phone, email, address, city, "
            "latitude, longitude) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (name, lic, person, phone, email, _text(f.get("address"), "Address", 255, False),
             _text(f.get("city"), "City", 100, False) or "Chattogram", lat, lon),
        )
        db.execute(
            "INSERT INTO PORTAL_ACCOUNT (email, password_hash, account_type, hospital_id) VALUES (%s,%s,'HOSPITAL',%s)",
            (email, hash_password(password), hid),
        )
        log_audit(db, "INSERT", "HOSPITAL", None, None, f"hospital_id={hid}; self-registered")
        db.commit()
    except Exception:
        db.rollback()
        raise
    return hid


# ------------------------------------------------------------------ stock
def public_stock(db):
    return db.query(
        "SELECT blood_group, component_type, COUNT(*) AS units, SUM(volume_ml) AS volume_ml, "
        "MIN(expiration_date) AS nearest_expiry FROM active_blood_overview "
        "GROUP BY blood_group, component_type ORDER BY blood_group, component_type"
    )


def expire_housekeeping(db):
    """Discard expired units, expire old unanswered notifications."""
    n, _ = db.execute(
        "UPDATE BLOOD_UNIT SET status = 'Discarded' WHERE expiration_date < %s "
        "AND status IN ('Quarantine','Available','Reserved')",
        (today().isoformat(),),
    )
    if n:
        log_audit(db, "EXPIRE", "BLOOD_UNIT", None, None, f"{n} expired unit(s) auto-discarded")
    cutoff = (datetime.now() - timedelta(hours=config.NOTIFICATION_EXPIRY_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "UPDATE DONOR_BLOOD_REQUEST SET notification_status = 'Expired' "
        "WHERE notification_status IN ('Queued','Sent') AND created_at < %s",
        (cutoff,),
    )


# ------------------------------------------------- matching + notification
def _match_donors_python(db, request_id, radius_km):
    """SQLite equivalent of sp_find_nearby_donors (inserts 'Queued' rows)."""
    req = db.one(
        "SELECT br.blood_type_required, br.request_status, h.latitude, h.longitude "
        "FROM BLOOD_REQUEST br JOIN HOSPITAL h ON h.hospital_id = br.hospital_id WHERE br.request_id = %s",
        (request_id,),
    )
    if not req:
        raise AppError("Blood request not found", 404)
    if req["latitude"] is None or req["longitude"] is None:
        raise AppError("Hospital coordinates are missing")
    if req["request_status"] not in OPEN_STATES:
        raise AppError("This blood request is not open")
    cutoff = (today() - timedelta(days=config.DONATION_GAP_DAYS)).isoformat()
    donors = db.query(
        "SELECT donor_id, dob, latitude, longitude FROM DONOR "
        "WHERE blood_group = %s AND is_active = 1 AND is_available = 1 AND location_consent = 1 "
        "AND notification_opt_in = 1 AND latitude IS NOT NULL AND longitude IS NOT NULL "
        "AND (last_donation_date IS NULL OR last_donation_date <= %s)",
        (req["blood_type_required"], cutoff),
    )
    for d in donors:
        if _age(d["dob"]) < 18:
            continue
        dist = haversine_km(d["latitude"], d["longitude"], req["latitude"], req["longitude"])
        if dist > radius_km:
            continue
        db.execute(
            "INSERT INTO DONOR_BLOOD_REQUEST (request_id, donor_id, distance_km, notification_status, delivery_channel) "
            "VALUES (%s, %s, %s, 'Queued', 'App') "
            "ON CONFLICT(request_id, donor_id) DO UPDATE SET distance_km = excluded.distance_km",
            (request_id, d["donor_id"], round(dist, 2)),
        )


def dispatch_queued(db, request_id):
    """'Send' every queued notification (in-app push; SMS/email would plug in here)."""
    pending = db.query(
        "SELECT dbr.donor_request_id, d.first_name, d.contact_number, dbr.distance_km "
        "FROM DONOR_BLOOD_REQUEST dbr JOIN DONOR d ON d.donor_id = dbr.donor_id "
        "WHERE dbr.request_id = %s AND dbr.notification_status = 'Queued'",
        (request_id,),
    )
    if not pending:
        return 0
    n, _ = db.execute(
        "UPDATE DONOR_BLOOD_REQUEST SET notification_status = 'Sent', sent_at = %s "
        "WHERE request_id = %s AND notification_status = 'Queued'",
        (now_str(), request_id),
    )
    for p in pending:
        log.info("[PUSH] request #%s -> donor %s (%s) %.2f km away", request_id, p["first_name"],
                 p["contact_number"], p["distance_km"])
    return n


def notify_donors(db, request_id, radius_km, actor, staff_id=None):
    try:
        radius_km = float(radius_km)
    except (TypeError, ValueError):
        raise AppError("Radius must be a number.")
    if not 0 < radius_km <= 100:
        raise AppError("Radius must be between 0 and 100 km.")
    if IS_MYSQL:
        db.call("sp_find_nearby_donors", (request_id, radius_km))
    else:
        _match_donors_python(db, request_id, radius_km)
    sent = dispatch_queued(db, request_id)
    total = db.one("SELECT COUNT(*) AS c FROM DONOR_BLOOD_REQUEST WHERE request_id = %s", (request_id,))["c"]
    log_audit(db, "NOTIFY", "DONOR_BLOOD_REQUEST", staff_id, None,
              f"request_id={request_id}; radius_km={radius_km}; newly_notified={sent}; total_matched={total}; by={actor}")
    return {"newly_notified": sent, "total_matched": total, "radius_km": radius_km}


# ------------------------------------------------------- hospital portal
_REQ_COUNTS = (
    "(SELECT COUNT(*) FROM DONOR_BLOOD_REQUEST x WHERE x.request_id = br.request_id) AS notified, "
    "(SELECT COUNT(*) FROM DONOR_BLOOD_REQUEST x WHERE x.request_id = br.request_id "
    "   AND x.notification_status = 'Accepted') AS accepted, "
    "(SELECT COUNT(*) FROM DONOR_BLOOD_REQUEST x WHERE x.request_id = br.request_id "
    "   AND x.notification_status = 'Rejected') AS rejected, "
    "(SELECT COUNT(*) FROM DONOR_BLOOD_REQUEST x WHERE x.request_id = br.request_id "
    "   AND x.notification_status = 'Sent') AS awaiting, "
    "(SELECT COUNT(*) FROM TRANSFER_FULFILLMENT t WHERE t.request_id = br.request_id) AS units_issued"
)


def create_request(db, hospital_id, data, actor):
    group = _enum(data.get("blood_type_required"), BLOOD_GROUPS, "blood group")
    comp = _enum(data.get("component_required"), COMPONENTS, "component")
    units = _int(data.get("units_requested"), "Units", 1, 50)
    urgency = _enum(data.get("urgency_level", "Routine"), URGENCIES, "urgency")
    _, rid = db.execute(
        "INSERT INTO BLOOD_REQUEST (hospital_id, blood_type_required, component_required, units_requested, urgency_level) "
        "VALUES (%s, %s, %s, %s, %s)",
        (hospital_id, group, comp, units, urgency),
    )
    log_audit(db, "INSERT", "BLOOD_REQUEST", None, None,
              f"request_id={rid}; {units}x {group} {comp}; urgency={urgency}; by={actor}")
    result = {"request_id": rid, "newly_notified": 0, "total_matched": 0, "radius_km": None}
    if data.get("auto_notify", True):
        radius = data.get("radius_km") or URGENCY_RADIUS_KM[urgency]
        result.update(notify_donors(db, rid, radius, actor))
    return result


def _own_request(db, request_id, hospital_id):
    r = db.one(
        "SELECT br.*, h.hospital_name, " + _REQ_COUNTS +
        " FROM BLOOD_REQUEST br JOIN HOSPITAL h ON h.hospital_id = br.hospital_id WHERE br.request_id = %s",
        (request_id,),
    )
    if not r or (hospital_id is not None and r["hospital_id"] != hospital_id):
        raise AppError("Request not found.", 404)
    return r


def hospital_requests(db, hospital_id):
    return db.query(
        "SELECT br.*, " + _REQ_COUNTS + " FROM BLOOD_REQUEST br WHERE br.hospital_id = %s "
        "ORDER BY br.request_id DESC",
        (hospital_id,),
    )


def request_detail(db, request_id, hospital_id=None):
    req = _own_request(db, request_id, hospital_id)
    donors = db.query(
        "SELECT dbr.donor_request_id, d.first_name, d.last_name, d.blood_group, dbr.distance_km, "
        "dbr.notification_status, dbr.delivery_channel, dbr.sent_at, dbr.responded_at, dbr.response_note, "
        "CASE WHEN dbr.notification_status = 'Accepted' THEN d.contact_number ELSE NULL END AS contact_number "
        "FROM DONOR_BLOOD_REQUEST dbr JOIN DONOR d ON d.donor_id = dbr.donor_id "
        "WHERE dbr.request_id = %s ORDER BY dbr.distance_km ASC",
        (request_id,),
    )
    return {"request": req, "donors": donors}


def _cancel_open_notifications(db, request_id, note):
    db.execute(
        "UPDATE DONOR_BLOOD_REQUEST SET notification_status = 'Cancelled', response_note = %s "
        "WHERE request_id = %s AND notification_status IN ('Queued','Sent')",
        (note, request_id),
    )


def cancel_request(db, request_id, hospital_id, actor):
    req = _own_request(db, request_id, hospital_id)
    if req["request_status"] not in OPEN_STATES:
        raise AppError("Only open requests can be cancelled.")
    db.execute("UPDATE BLOOD_REQUEST SET request_status = 'Cancelled' WHERE request_id = %s", (request_id,))
    _cancel_open_notifications(db, request_id, "Request cancelled by hospital")
    log_audit(db, "UPDATE", "BLOOD_REQUEST", None, f"request_id={request_id}; status={req['request_status']}",
              f"request_id={request_id}; status=Cancelled; by={actor}")


# ---------------------------------------------------------- donor portal
def donor_profile(db, donor_id):
    d = db.one(
        "SELECT donor_id, first_name, last_name, blood_group, dob, contact_number, address, city, latitude, "
        "longitude, location_consent, notification_opt_in, is_available, last_donation_date FROM DONOR "
        "WHERE donor_id = %s", (donor_id,))
    if not d:
        raise AppError("Donor not found.", 404)
    d["age"] = _age(d["dob"])
    next_ok = None
    if d["last_donation_date"]:
        next_ok = date.fromisoformat(d["last_donation_date"]) + timedelta(days=config.DONATION_GAP_DAYS)
    d["next_eligible_date"] = next_ok.isoformat() if next_ok else None
    d["eligible_now"] = d["age"] >= 18 and (next_ok is None or next_ok <= today())
    d["will_receive_alerts"] = bool(
        d["eligible_now"] and d["is_available"] and d["notification_opt_in"]
        and d["location_consent"] and d["latitude"] is not None
    )
    return d


def update_donor_profile(db, donor_id, data):
    cur = donor_profile(db, donor_id)
    consent = bool(data.get("location_consent", cur["location_consent"]))
    lat, lon = cur["latitude"], cur["longitude"]
    if "latitude" in data or "longitude" in data:
        lat, lon = _coord(data.get("latitude"), data.get("longitude"))
    if not consent:
        lat = lon = None  # privacy: withdrawing consent erases the stored location
    elif lat is None:
        raise AppError("Choose your area (or use your location) before enabling location consent.")
    db.execute(
        "UPDATE DONOR SET is_available = %s, notification_opt_in = %s, location_consent = %s, "
        "latitude = %s, longitude = %s, address = %s, city = %s WHERE donor_id = %s",
        (int(bool(data.get("is_available", cur["is_available"]))),
         int(bool(data.get("notification_opt_in", cur["notification_opt_in"]))),
         int(consent), lat, lon,
         _text(data.get("address", cur["address"]), "Address", 255, False),
         _text(data.get("city", cur["city"]), "City", 100, False), donor_id),
    )


def donor_notifications(db, donor_id):
    rows = db.query(
        "SELECT dbr.donor_request_id, dbr.request_id, dbr.distance_km, dbr.notification_status, "
        "dbr.sent_at, dbr.responded_at, dbr.response_note, br.blood_type_required, br.component_required, "
        "br.units_requested, br.urgency_level, br.request_status, h.hospital_name, h.address AS hospital_address, "
        "h.city AS hospital_city, h.phone AS hospital_phone "
        "FROM DONOR_BLOOD_REQUEST dbr "
        "JOIN BLOOD_REQUEST br ON br.request_id = dbr.request_id "
        "JOIN HOSPITAL h ON h.hospital_id = br.hospital_id "
        "WHERE dbr.donor_id = %s AND dbr.notification_status <> 'Queued' "
        "ORDER BY dbr.donor_request_id DESC",
        (donor_id,),
    )
    for r in rows:
        r["request_open"] = r["request_status"] in OPEN_STATES
    return rows


def donor_history(db, donor_id):
    return db.query(
        "SELECT unit_id, component_type, volume_ml, collection_date, status FROM BLOOD_UNIT "
        "WHERE donor_id = %s ORDER BY collection_date DESC, unit_id DESC", (donor_id,))


def donor_respond(db, donor_id, donor_request_id, response, note):
    response = (response or "").upper()
    if response not in ("ACCEPT", "REJECT"):
        raise AppError("Response must be ACCEPT or REJECT.")
    note = _text(note, "Note", 255, False)
    row = db.one(
        "SELECT dbr.request_id, br.request_status FROM DONOR_BLOOD_REQUEST dbr "
        "JOIN BLOOD_REQUEST br ON br.request_id = dbr.request_id "
        "WHERE dbr.donor_request_id = %s AND dbr.donor_id = %s", (donor_request_id, donor_id))
    if not row:
        raise AppError("Notification not found.", 404)
    if row["request_status"] not in OPEN_STATES:
        raise AppError("This request is no longer open.")
    if IS_MYSQL:
        db.call("sp_respond_to_donor_request", (donor_request_id, donor_id, response, note))
    else:
        n, _ = db.execute(
            "UPDATE DONOR_BLOOD_REQUEST SET notification_status = %s, responded_at = %s, response_note = %s "
            "WHERE donor_request_id = %s AND donor_id = %s AND notification_status IN ('Queued','Sent')",
            ("Accepted" if response == "ACCEPT" else "Rejected", now_str(), note, donor_request_id, donor_id),
        )
        if n == 0:
            raise AppError("Request not found or already answered")
    log_audit(db, "UPDATE", "DONOR_BLOOD_REQUEST", None, None,
              f"donor_request_id={donor_request_id}; donor_id={donor_id}; response={response}")


# ---------------------------------------------------------- staff portal
def staff_overview(db):
    expire_housekeeping(db)
    soon = (today() + timedelta(days=3)).isoformat()
    c = lambda sql, p=(): db.one(sql, p)["c"]  # noqa: E731
    return {
        "stats": {
            "available_units": c("SELECT COUNT(*) AS c FROM active_blood_overview"),
            "quarantine_units": c("SELECT COUNT(*) AS c FROM BLOOD_UNIT WHERE status = 'Quarantine'"),
            "expiring_soon": c("SELECT COUNT(*) AS c FROM active_blood_overview WHERE expiration_date <= %s", (soon,)),
            "open_requests": c("SELECT COUNT(*) AS c FROM pending_request_overview"),
            "critical_open": c("SELECT COUNT(*) AS c FROM pending_request_overview WHERE urgency_level = 'Critical'"),
            "donors": c("SELECT COUNT(*) AS c FROM DONOR WHERE is_active = 1"),
            "awaiting_collection": c(
                "SELECT COUNT(*) AS c FROM DONOR_BLOOD_REQUEST dbr JOIN BLOOD_REQUEST br ON br.request_id = dbr.request_id "
                "WHERE dbr.notification_status = 'Accepted' AND br.request_status IN ('Pending','Partially Fulfilled')"),
        },
        "stock": public_stock(db),
        "top_donors": db.query(
            "SELECT CONCAT_PLACEHOLDER AS donor_name, COUNT(b.unit_id) AS total_collected_units FROM DONOR d "
            "LEFT JOIN BLOOD_UNIT b ON b.donor_id = d.donor_id GROUP BY d.donor_id, d.first_name, d.last_name "
            "ORDER BY total_collected_units DESC, donor_name LIMIT 5".replace(
                "CONCAT_PLACEHOLDER", "CONCAT(d.first_name, ' ', d.last_name)" if IS_MYSQL
                else "d.first_name || ' ' || d.last_name")),
        "top_hospitals": db.query(
            "SELECT h.hospital_name, COUNT(br.request_id) AS times_requested FROM HOSPITAL h "
            "LEFT JOIN BLOOD_REQUEST br ON br.hospital_id = h.hospital_id GROUP BY h.hospital_id, h.hospital_name "
            "ORDER BY times_requested DESC"),
        "top_groups": db.query(
            "SELECT blood_type_required AS blood_group, COUNT(*) AS total_requests FROM BLOOD_REQUEST "
            "GROUP BY blood_type_required ORDER BY total_requests DESC"),
    }


def staff_requests(db):
    return db.query(
        "SELECT br.*, h.hospital_name, h.city, " + _REQ_COUNTS + ", "
        "(SELECT COUNT(*) FROM active_blood_overview a WHERE a.blood_group = br.blood_type_required "
        "   AND a.component_type = br.component_required) AS matching_stock "
        "FROM BLOOD_REQUEST br JOIN HOSPITAL h ON h.hospital_id = br.hospital_id "
        "ORDER BY CASE WHEN br.request_status IN ('Pending','Partially Fulfilled') THEN 0 ELSE 1 END, "
        "CASE br.urgency_level WHEN 'Critical' THEN 0 WHEN 'Emergency' THEN 1 ELSE 2 END, br.request_id DESC"
    )


def available_units_for_request(db, request_id):
    req = db.one("SELECT blood_type_required, component_required FROM BLOOD_REQUEST WHERE request_id = %s",
                 (request_id,))
    if not req:
        raise AppError("Request not found.", 404)
    g, c = req["blood_type_required"], req["component_required"]
    if IS_MYSQL:
        return db.call("sp_get_available_blood", (g, c, None))
    return db.query(
        "SELECT unit_id, component_type, blood_group, volume_ml, collection_date, expiration_date, donor_name "
        "FROM active_blood_overview WHERE blood_group = %s AND component_type = %s "
        "ORDER BY expiration_date, unit_id", (g, c))


def fulfill_request(db, request_id, unit_id, staff_id):
    if IS_MYSQL:
        res = db.call("sp_fulfill_request", (request_id, unit_id, staff_id))
        out = res[0] if res else {}
    else:
        db.begin()
        try:
            req = db.one("SELECT blood_type_required, component_required, units_requested, request_status "
                         "FROM BLOOD_REQUEST WHERE request_id = %s", (request_id,))
            if not req:
                raise AppError("Request not found")
            if req["request_status"] not in OPEN_STATES:
                raise AppError("Request is not open")
            unit = db.one("SELECT blood_group, component_type, status, expiration_date FROM BLOOD_UNIT "
                          "WHERE unit_id = %s", (unit_id,))
            if not unit:
                raise AppError("Blood unit not found")
            if unit["blood_group"] != req["blood_type_required"] or unit["component_type"] != req["component_required"]:
                raise AppError("Blood group/component does not match request")
            if unit["status"] != "Available" or unit["expiration_date"] < today().isoformat():
                raise AppError("Blood unit is unavailable or expired")
            ok = db.one("SELECT COUNT(*) AS c FROM TESTING_SCREENING WHERE unit_id = %s AND overall_clearance = 1 "
                        "AND hiv_status = 'Negative' AND hep_b_status = 'Negative' AND hep_c_status = 'Negative' "
                        "AND malaria_status = 'Negative'", (unit_id,))["c"]
            if ok == 0:
                raise AppError("Unit has no valid cleared screening record")
            issued = db.one("SELECT COUNT(*) AS c FROM TRANSFER_FULFILLMENT WHERE request_id = %s", (request_id,))["c"]
            if issued >= req["units_requested"]:
                raise AppError("Requested quantity already fulfilled")
            db.execute("INSERT INTO TRANSFER_FULFILLMENT (request_id, unit_id, dispatched_by) VALUES (%s,%s,%s)",
                       (request_id, unit_id, staff_id))
            db.execute("UPDATE BLOOD_UNIT SET status = 'Issued' WHERE unit_id = %s", (unit_id,))
            issued += 1
            status = "Completed" if issued >= req["units_requested"] else "Partially Fulfilled"
            db.execute("UPDATE BLOOD_REQUEST SET request_status = %s WHERE request_id = %s", (status, request_id))
            db.commit()
            out = {"units_fulfilled": issued, "updated_request_status": status}
        except Exception:
            db.rollback()
            raise
    if out.get("updated_request_status") == "Completed":
        _cancel_open_notifications(db, request_id, "Request fulfilled - thank you!")
    log_audit(db, "ISSUE", "TRANSFER_FULFILLMENT", staff_id, None,
              f"request_id={request_id}; unit_id={unit_id}; status={out.get('updated_request_status')}")
    return out


def staff_inventory(db):
    rows = db.query(
        "SELECT b.unit_id, b.donor_id, b.component_type, b.blood_group, b.volume_ml, b.collection_date, "
        "b.expiration_date, b.status, d.first_name, d.last_name, ts.test_id, ts.hiv_status, ts.hep_b_status, "
        "ts.hep_c_status, ts.malaria_status, ts.overall_clearance FROM BLOOD_UNIT b "
        "JOIN DONOR d ON d.donor_id = b.donor_id LEFT JOIN TESTING_SCREENING ts ON ts.unit_id = b.unit_id "
        "ORDER BY CASE b.status WHEN 'Quarantine' THEN 0 WHEN 'Available' THEN 1 ELSE 2 END, "
        "b.expiration_date, b.unit_id")
    t = today()
    for r in rows:
        r["donor_name"] = f"{r.pop('first_name')} {r.pop('last_name')}"
        r["days_left"] = (date.fromisoformat(r["expiration_date"]) - t).days
        results = [r["hiv_status"], r["hep_b_status"], r["hep_c_status"], r["malaria_status"]]
        if r["test_id"] is None:
            r["screening"] = "Not tested"
        elif "Positive" in results:
            r["screening"] = "Rejected"
        elif r["overall_clearance"]:
            r["screening"] = "Cleared"
        else:
            r["screening"] = "Pending"
    return rows


def accepted_donors(db):
    rows = db.query(
        "SELECT dbr.donor_request_id, dbr.request_id, d.donor_id, d.first_name, d.last_name, d.blood_group, "
        "d.contact_number, d.last_donation_date, dbr.distance_km, dbr.responded_at, dbr.response_note, "
        "h.hospital_name, br.component_required, br.urgency_level "
        "FROM DONOR_BLOOD_REQUEST dbr JOIN DONOR d ON d.donor_id = dbr.donor_id "
        "JOIN BLOOD_REQUEST br ON br.request_id = dbr.request_id JOIN HOSPITAL h ON h.hospital_id = br.hospital_id "
        "WHERE dbr.notification_status = 'Accepted' AND br.request_status IN ('Pending','Partially Fulfilled') "
        "ORDER BY dbr.responded_at DESC")
    for r in rows:
        r["donor_name"] = f"{r.pop('first_name')} {r.pop('last_name')}"
        r["default_component"] = r["component_required"]
    return rows


def collect_donation(db, donor_id, data, staff_id):
    d = donor_profile(db, donor_id)
    comp = _enum(data.get("component_type"), COMPONENTS, "component")
    volume = _int(data.get("volume_ml") or DEFAULT_VOLUME_ML[comp], "Volume (ml)", 50, 1000)
    try:
        coll = date.fromisoformat(data.get("collection_date") or today().isoformat())
    except ValueError:
        raise AppError("Invalid collection date.")
    if coll > today():
        raise AppError("Collection date cannot be in the future.")
    if d["age"] < 18:
        raise AppError("Donor is under 18 and cannot donate.")
    if d["last_donation_date"]:
        ok_on = date.fromisoformat(d["last_donation_date"]) + timedelta(days=config.DONATION_GAP_DAYS)
        if coll < ok_on:
            raise AppError(f"Donor is not eligible until {ok_on.isoformat()} (90-day rule).")
    exp = coll + timedelta(days=SHELF_LIFE_DAYS[comp])
    if IS_MYSQL:
        res = db.call("sp_create_blood_unit", (donor_id, comp, d["blood_group"], volume, coll.isoformat(), exp.isoformat()))
        unit_id = res[0]["new_unit_id"]
    else:
        _, unit_id = db.execute(
            "INSERT INTO BLOOD_UNIT (donor_id, component_type, blood_group, volume_ml, collection_date, "
            "expiration_date, status) VALUES (%s,%s,%s,%s,%s,%s,'Quarantine')",
            (donor_id, comp, d["blood_group"], volume, coll.isoformat(), exp.isoformat()))
    log_audit(db, "INSERT", "BLOOD_UNIT", staff_id, None,
              f"unit_id={unit_id}; donor_id={donor_id}; {comp} {d['blood_group']} {volume}ml; status=Quarantine")
    return {"unit_id": unit_id, "blood_group": d["blood_group"], "expiration_date": exp.isoformat()}


def submit_screening(db, unit_id, data, user_id):
    unit = db.one("SELECT status FROM BLOOD_UNIT WHERE unit_id = %s", (unit_id,))
    if not unit:
        raise AppError("Unit not found.", 404)
    if unit["status"] != "Quarantine":
        raise AppError("Only units in Quarantine can be screened.")
    res = {k: _enum(data.get(k), TEST_RESULTS, k.replace("_", " ")) for k in
           ("hiv_status", "hep_b_status", "hep_c_status", "malaria_status")}
    values = list(res.values())
    if "Positive" in values:
        clear, new_status = 0, "Discarded"
    elif all(v == "Negative" for v in values):
        clear, new_status = 1, "Available"
    else:
        clear, new_status = 0, "Quarantine"
    existing = db.one("SELECT test_id FROM TESTING_SCREENING WHERE unit_id = %s", (unit_id,))
    if existing:
        db.execute("UPDATE TESTING_SCREENING SET hiv_status=%s, hep_b_status=%s, hep_c_status=%s, malaria_status=%s, "
                   "overall_clearance=%s, tested_by_user=%s WHERE unit_id=%s",
                   (*values, clear, user_id, unit_id))
    else:
        db.execute("INSERT INTO TESTING_SCREENING (unit_id, hiv_status, hep_b_status, hep_c_status, malaria_status, "
                   "overall_clearance, tested_by_user) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                   (unit_id, *values, clear, user_id))
    if new_status != "Quarantine":
        db.execute("UPDATE BLOOD_UNIT SET status = %s WHERE unit_id = %s", (new_status, unit_id))
    log_audit(db, "SCREEN", "TESTING_SCREENING", user_id, None,
              f"unit_id={unit_id}; results={'/'.join(values)}; clearance={bool(clear)}; unit_status={new_status}")
    return {"unit_status": new_status, "cleared": bool(clear)}


def discard_unit(db, unit_id, user_id):
    unit = db.one("SELECT status FROM BLOOD_UNIT WHERE unit_id = %s", (unit_id,))
    if not unit:
        raise AppError("Unit not found.", 404)
    if unit["status"] in ("Issued", "Transfused", "Discarded"):
        raise AppError(f"A unit that is {unit['status']} cannot be discarded.")
    db.execute("UPDATE BLOOD_UNIT SET status = 'Discarded' WHERE unit_id = %s", (unit_id,))
    log_audit(db, "DISCARD", "BLOOD_UNIT", user_id, None, f"unit_id={unit_id}; manually discarded")


def staff_donors(db):
    rows = db.query(
        "SELECT donor_id, first_name, last_name, blood_group, dob, contact_number, city, location_consent, "
        "notification_opt_in, is_available, is_active, last_donation_date FROM DONOR ORDER BY donor_id")
    for r in rows:
        r["donor_name"] = f"{r.pop('first_name')} {r.pop('last_name')}"
        age = _age(r["dob"])
        ok = age >= 18 and (not r["last_donation_date"] or
                            date.fromisoformat(r["last_donation_date"]) + timedelta(days=config.DONATION_GAP_DAYS) <= today())
        r["eligible"] = ok
        r["age"] = age
    return rows


def staff_hospitals(db):
    return db.query("SELECT hospital_id, hospital_name, license_number, contact_person, phone, email, city, "
                    "latitude, longitude FROM HOSPITAL ORDER BY hospital_id")


def notification_log(db):
    return db.query(
        "SELECT dbr.donor_request_id, dbr.request_id, h.hospital_name, d.first_name, d.last_name, "
        "dbr.distance_km, dbr.delivery_channel, dbr.notification_status, dbr.sent_at, dbr.responded_at, "
        "dbr.response_note FROM DONOR_BLOOD_REQUEST dbr JOIN DONOR d ON d.donor_id = dbr.donor_id "
        "JOIN BLOOD_REQUEST br ON br.request_id = dbr.request_id JOIN HOSPITAL h ON h.hospital_id = br.hospital_id "
        "ORDER BY dbr.donor_request_id DESC LIMIT 60")


def audit_log(db):
    return db.query(
        "SELECT a.log_id, a.action_type, a.table_affected, a.old_values, a.new_values, a.created_at, "
        "u.name AS user_name FROM AUDIT_LOG a LEFT JOIN SYSTEM_USER u ON u.user_id = a.user_id "
        "ORDER BY a.log_id DESC LIMIT 100")
