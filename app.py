"""Blood Bank & Donor Management System - Flask web application.

Run:  python app.py        (after `python setup_db.py`)
"""
import logging
import os
import secrets
import socket
from functools import wraps

from flask import (Flask, abort, jsonify, redirect, render_template, request,
                   session, url_for)

import config
import db as dbmod
import services as svc
from db import AppError, get_db

app = Flask(__name__)
app.config.update(
    SECRET_KEY=config.SECRET_KEY,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    JSON_SORT_KEYS=False,
)
app.teardown_appcontext(dbmod.close_db)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
logging.getLogger("werkzeug").setLevel(logging.WARNING)

HOME_FOR = {"staff": "staff_page", "hospital": "hospital_page", "donor": "donor_page"}

# Chattogram quick-pick areas (approximate demo coordinates, not survey data)
AREAS = [
    ("GEC Circle", 22.3595, 91.8213), ("Agrabad", 22.3250, 91.8120), ("Chawkbazar", 22.3510, 91.8370),
    ("Panchlaish", 22.3650, 91.8250), ("Halishahar", 22.3320, 91.7790), ("Pahartali", 22.3890, 91.8120),
    ("Muradpur", 22.3740, 91.8300), ("Near CMCH", 22.3590, 91.8010), ("Near Evercare", 22.3850, 91.8820),
    ("Bashundhara-side (far)", 22.4800, 91.9200),
]


# ---------------------------------------------------------------- security
@app.before_request
def csrf_protect():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        token = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if not token or not secrets.compare_digest(token, session["csrf"]):
            if request.path.startswith("/api/"):
                return jsonify(error="Session expired - please reload the page."), 400
            abort(400)


@app.after_request
def no_cache_api(resp):
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.context_processor
def inject_globals():
    return {"user": session.get("u"), "csrf_token": session.get("csrf"), "demo_mode": config.DEMO_MODE}


def current_user():
    return session.get("u")


def require(kind, *roles):
    """Decorator: logged-in user of `kind` (and optionally one of `roles` for staff)."""

    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            u = current_user()
            is_api = request.path.startswith("/api/")
            if not u:
                if is_api:
                    return jsonify(error="Please log in."), 401
                return redirect(url_for("login", next=request.path))
            if u["kind"] != kind:
                if is_api:
                    return jsonify(error="Not allowed for your account type."), 403
                return redirect(url_for(HOME_FOR[u["kind"]]))
            if roles and u["role"] not in roles:
                if is_api:
                    return jsonify(error=f"Your role ({u['role']}) cannot do this."), 403
                abort(403)
            return fn(*a, **kw)

        return wrapper

    return deco


@app.errorhandler(AppError)
def handle_app_error(err):
    if request.path.startswith("/api/"):
        return jsonify(error=err.message), err.status
    return render_template("error.html", message=err.message, code=err.status), err.status


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", message="You do not have permission to view this page.", code=403), 403


@app.errorhandler(404)
def not_found(_e):
    if request.path.startswith("/api/"):
        return jsonify(error="Not found."), 404
    return render_template("error.html", message="Page not found.", code=404), 404


@app.errorhandler(400)
def bad_request(_e):
    return render_template("error.html", message="Bad request (try reloading the page).", code=400), 400


@app.errorhandler(Exception)
def unexpected(err):
    if hasattr(err, "code") and isinstance(err.code, int):  # HTTPException we did not map
        return err
    app.logger.exception("Unhandled error")
    if request.path.startswith("/api/"):
        return jsonify(error="Server error. Check the terminal for details."), 500
    return render_template("error.html", message="Server error. Check the terminal for details.", code=500), 500


def body():
    return request.get_json(silent=True) or {}


# ------------------------------------------------------------------- pages
def demo_accounts(db):
    staff = [
        {"email": "admin@example.test", "label": "System Admin", "role": "Admin - everything"},
        {"email": "staff@example.test", "label": "Blood Bank Staff", "role": "Requests, issuing, collection"},
        {"email": "lab@example.test", "label": "Lab Technician", "role": "Screening, collection"},
    ]
    hospitals = db.query("SELECT email, hospital_name AS label FROM HOSPITAL ORDER BY hospital_id")
    donors = db.query(
        "SELECT pa.email, d.first_name, d.last_name, d.blood_group, d.notification_opt_in, d.is_available, "
        "d.location_consent FROM PORTAL_ACCOUNT pa JOIN DONOR d ON d.donor_id = pa.donor_id "
        "WHERE pa.account_type = 'DONOR' ORDER BY d.donor_id")
    donor_list = []
    for d in donors:
        flag = ""
        if not d["location_consent"]:
            flag = "no location consent"
        elif not d["notification_opt_in"]:
            flag = "alerts off"
        elif not d["is_available"]:
            flag = "unavailable"
        donor_list.append({"email": d["email"], "label": f"{d['first_name']} {d['last_name']}",
                           "group": d["blood_group"], "flag": flag})
    return staff, hospitals, donor_list


@app.get("/")
def index():
    staff = hospitals = donors = []
    if config.DEMO_MODE:
        staff, hospitals, donors = demo_accounts(get_db())
    return render_template("index.html", demo_staff=staff, demo_hospitals=hospitals, demo_donors=donors,
                           demo_password=config.DEMO_PASSWORD, backend=config.DB_BACKEND)


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        try:
            u = svc.authenticate(get_db(), request.form.get("email"), request.form.get("password"))
            session.clear()
            session["u"] = u
            session["csrf"] = secrets.token_hex(16)
            nxt = request.args.get("next", "")
            if nxt.startswith("/") and not nxt.startswith("//") and nxt.startswith("/" + u["kind"]):
                return redirect(nxt)
            return redirect(url_for(HOME_FOR[u["kind"]]))
        except AppError as e:
            error = e.message
    return render_template("login.html", error=error, email=request.form.get("email", request.args.get("email", "")))


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/register/donor", methods=["GET", "POST"])
def register_donor():
    error = None
    if request.method == "POST":
        f = request.form.to_dict()
        f["location_consent"] = request.form.get("location_consent") == "on"
        f["notification_opt_in"] = request.form.get("notification_opt_in") == "on"
        try:
            svc.register_donor(get_db(), f)
            u = svc.authenticate(get_db(), f.get("email"), f.get("password"))
            session.clear()
            session["u"] = u
            session["csrf"] = secrets.token_hex(16)
            return redirect(url_for("donor_page"))
        except AppError as e:
            error = e.message
    return render_template("register_donor.html", error=error, areas=AREAS, groups=svc.BLOOD_GROUPS,
                           form=request.form)


@app.route("/register/hospital", methods=["GET", "POST"])
def register_hospital():
    error = None
    if request.method == "POST":
        try:
            svc.register_hospital(get_db(), request.form.to_dict())
            u = svc.authenticate(get_db(), request.form.get("email"), request.form.get("password"))
            session.clear()
            session["u"] = u
            session["csrf"] = secrets.token_hex(16)
            return redirect(url_for("hospital_page"))
        except AppError as e:
            error = e.message
    return render_template("register_hospital.html", error=error, areas=AREAS, form=request.form)


@app.get("/hospital")
@require("hospital")
def hospital_page():
    return render_template("hospital.html", groups=svc.BLOOD_GROUPS, components=svc.COMPONENTS,
                           urgencies=svc.URGENCIES, radius_defaults=svc.URGENCY_RADIUS_KM)


@app.get("/donor")
@require("donor")
def donor_page():
    return render_template("donor.html", areas=AREAS)


@app.get("/staff")
@require("staff")
def staff_page():
    return render_template("staff.html", components=svc.COMPONENTS, shelf=svc.SHELF_LIFE_DAYS,
                           volumes=svc.DEFAULT_VOLUME_ML, radius_defaults=svc.URGENCY_RADIUS_KM)


# --------------------------------------------------------------- public API
@app.get("/api/stock")
def api_stock():
    return jsonify(stock=svc.public_stock(get_db()), groups=svc.BLOOD_GROUPS)


# ------------------------------------------------------------ hospital API
@app.get("/api/hospital/requests")
@require("hospital")
def api_h_requests():
    return jsonify(requests=svc.hospital_requests(get_db(), current_user()["id"]))


@app.post("/api/hospital/requests")
@require("hospital")
def api_h_create():
    u = current_user()
    res = svc.create_request(get_db(), u["id"], body(), f"hospital:{u['id']}")
    return jsonify(res), 201


@app.get("/api/hospital/requests/<int:rid>")
@require("hospital")
def api_h_detail(rid):
    return jsonify(svc.request_detail(get_db(), rid, current_user()["id"]))


@app.post("/api/hospital/requests/<int:rid>/notify")
@require("hospital")
def api_h_notify(rid):
    u = current_user()
    svc.request_detail(get_db(), rid, u["id"])  # ownership check
    return jsonify(svc.notify_donors(get_db(), rid, body().get("radius_km"), f"hospital:{u['id']}"))


@app.post("/api/hospital/requests/<int:rid>/cancel")
@require("hospital")
def api_h_cancel(rid):
    u = current_user()
    svc.cancel_request(get_db(), rid, u["id"], f"hospital:{u['id']}")
    return jsonify(ok=True)


# --------------------------------------------------------------- donor API
@app.get("/api/donor/me")
@require("donor")
def api_d_me():
    db = get_db()
    return jsonify(profile=svc.donor_profile(db, current_user()["id"]),
                   history=svc.donor_history(db, current_user()["id"]))


@app.post("/api/donor/me")
@require("donor")
def api_d_update():
    svc.update_donor_profile(get_db(), current_user()["id"], body())
    return jsonify(profile=svc.donor_profile(get_db(), current_user()["id"]))


@app.get("/api/donor/notifications")
@require("donor")
def api_d_notifications():
    db = get_db()
    svc.expire_housekeeping(db)
    return jsonify(notifications=svc.donor_notifications(db, current_user()["id"]))


@app.post("/api/donor/notifications/<int:nid>/respond")
@require("donor")
def api_d_respond(nid):
    b = body()
    svc.donor_respond(get_db(), current_user()["id"], nid, b.get("response"), b.get("note"))
    return jsonify(ok=True)


# --------------------------------------------------------------- staff API
ALL_STAFF = ("ADMIN", "STAFF", "LAB_TECH")
DESK = ("ADMIN", "STAFF")
LAB = ("ADMIN", "LAB_TECH")


@app.get("/api/staff/overview")
@require("staff")
def api_s_overview():
    data = svc.staff_overview(get_db())
    data["role"] = current_user()["role"]
    return jsonify(data)


@app.get("/api/staff/requests")
@require("staff", *DESK)
def api_s_requests():
    return jsonify(requests=svc.staff_requests(get_db()))


@app.get("/api/staff/requests/<int:rid>")
@require("staff", *DESK)
def api_s_request(rid):
    db = get_db()
    out = svc.request_detail(db, rid)
    out["units"] = svc.available_units_for_request(db, rid)
    return jsonify(out)


@app.post("/api/staff/requests/<int:rid>/fulfill")
@require("staff", *DESK)
def api_s_fulfill(rid):
    unit_id = body().get("unit_id")
    try:
        unit_id = int(unit_id)
    except (TypeError, ValueError):
        raise AppError("Choose a blood unit.")
    return jsonify(svc.fulfill_request(get_db(), rid, unit_id, current_user()["id"]))


@app.post("/api/staff/requests/<int:rid>/notify")
@require("staff", *DESK)
def api_s_notify(rid):
    u = current_user()
    return jsonify(svc.notify_donors(get_db(), rid, body().get("radius_km"), f"staff:{u['name']}", u["id"]))


@app.get("/api/staff/inventory")
@require("staff")
def api_s_inventory():
    db = get_db()
    svc.expire_housekeeping(db)
    return jsonify(units=svc.staff_inventory(db))


@app.get("/api/staff/accepted")
@require("staff")
def api_s_accepted():
    return jsonify(donors=svc.accepted_donors(get_db()))


@app.post("/api/staff/collect")
@require("staff")
def api_s_collect():
    b = body()
    try:
        donor_id = int(b.get("donor_id"))
    except (TypeError, ValueError):
        raise AppError("Choose a donor.")
    return jsonify(svc.collect_donation(get_db(), donor_id, b, current_user()["id"])), 201


@app.post("/api/staff/units/<int:uid>/screen")
@require("staff", *LAB)
def api_s_screen(uid):
    return jsonify(svc.submit_screening(get_db(), uid, body(), current_user()["id"]))


@app.post("/api/staff/units/<int:uid>/discard")
@require("staff", *LAB)
def api_s_discard(uid):
    svc.discard_unit(get_db(), uid, current_user()["id"])
    return jsonify(ok=True)


@app.get("/api/staff/donors")
@require("staff")
def api_s_donors():
    return jsonify(donors=svc.staff_donors(get_db()))


@app.get("/api/staff/hospitals")
@require("staff")
def api_s_hospitals():
    return jsonify(hospitals=svc.staff_hospitals(get_db()))


@app.get("/api/staff/notifications")
@require("staff")
def api_s_notifications():
    return jsonify(log=svc.notification_log(get_db()))


@app.get("/api/staff/audit")
@require("staff", "ADMIN")
def api_s_audit():
    return jsonify(audit=svc.audit_log(get_db()))


# -------------------------------------------------------------------- main
def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


if __name__ == "__main__":
    if config.DB_BACKEND == "sqlite" and not os.path.exists(config.SQLITE_PATH):
        raise SystemExit("Database not found. Run:  python setup_db.py")
    print("\n  Blood Bank & Donor Management System")
    print(f"  database backend : {config.DB_BACKEND}")
    print(f"  this computer    : http://localhost:{config.PORT}   (or http://127.0.0.1:{config.PORT} for a 2nd login)")
    ip = lan_ip()
    if ip:
        print(f"  phone / other PC : http://{ip}:{config.PORT}   (same Wi-Fi)")
    print("  Ctrl+C to stop\n")
    app.run(host="0.0.0.0", port=config.PORT, threaded=True, debug=False)
