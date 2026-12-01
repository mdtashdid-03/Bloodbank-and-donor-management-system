"""Create (or re-create) the database and load demo data.

    python setup_db.py          # asks before wiping the demo database
    python setup_db.py --yes    # no question

SQLite mode: builds bbdms.sqlite3 from sql/schema_sqlite.sql
MySQL mode : runs sql/01_schema_mysql.sql + sql/02_extension_mysql.sql
Both       : then adds demo accounts, donors, hospitals and inventory.
"""
import os
import sys
from datetime import date, timedelta

import config
import db as dbmod
import services as svc

SQL_DIR = os.path.join(config.BASE_DIR, "sql")


# ------------------------------------------------------------ SQL splitting
def split_sql(text):
    """Split a script into statements, honouring `DELIMITER xx` lines (MySQL client syntax)."""
    delimiter, buf, out = ";", [], []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith("DELIMITER "):
            delimiter = stripped.split(None, 1)[1].strip()
            continue
        if not buf and (not stripped or stripped.startswith("--")):
            continue
        buf.append(line)
        if stripped.endswith(delimiter):
            stmt = "\n".join(buf).rstrip()
            stmt = stmt[: -len(delimiter)].rstrip()
            if stmt:
                out.append(stmt)
            buf = []
    if "".join(buf).strip():
        out.append("\n".join(buf).strip())
    return out


def create_schema():
    if dbmod.IS_MYSQL:
        raw = dbmod.open_raw(database=False)
        cur = raw.cursor()
        for fname in ("01_schema_mysql.sql", "02_extension_mysql.sql"):
            with open(os.path.join(SQL_DIR, fname), encoding="utf-8") as fh:
                statements = split_sql(fh.read())
            print(f"  running {fname} ({len(statements)} statements)")
            for stmt in statements:
                try:
                    cur.execute(stmt)
                    while cur.nextset():
                        pass
                except Exception as exc:  # noqa: BLE001
                    print("\nSQL FAILED:\n", stmt[:300], "\n->", exc)
                    raise SystemExit(1)
        raw.close()
    else:
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(config.SQLITE_PATH + suffix):
                os.remove(config.SQLITE_PATH + suffix)
        raw = dbmod.open_raw()
        with open(os.path.join(SQL_DIR, "schema_sqlite.sql"), encoding="utf-8") as fh:
            raw.executescript(fh.read())
        raw.close()


# --------------------------------------------------------------- demo data
def d_ago(n):
    return (date.today() - timedelta(days=n)).isoformat()


# first, last, group, dob, phone, lat, lon, consent, opt_in, available, last_donation_days_ago, note
EXTRA_DONORS = [
    ("Rafiq", "Islam", "O+", "1993-04-18", "+8801710000011", 22.3650, 91.8050, 1, 1, 1, None),
    ("Sumaiya", "Akter", "O+", "1997-09-09", "+8801710000012", 22.3800, 91.8200, 1, 1, 1, None),
    ("Imran", "Hossain", "O+", "1990-12-01", "+8801710000013", 22.4100, 91.8400, 1, 1, 1, None),
    ("Mehedi", "Hasan", "O+", "1996-07-27", "+8801710000014", 22.4800, 91.9200, 1, 1, 1, None),
    ("Rima", "Sultana", "O+", "1999-02-14", "+8801710000015", None, None, 0, 1, 1, None),   # no location consent
    ("Kamrul", "Hasan", "O+", "1991-05-30", "+8801710000016", 22.3620, 91.8020, 1, 0, 1, None),  # alerts off
    ("Shirin", "Akter", "O+", "1994-10-10", "+8801710000017", 22.3700, 91.7950, 1, 1, 0, None),  # unavailable
    ("Jamal", "Uddin", "O+", "1989-03-03", "+8801710000018", 22.3620, 91.8100, 1, 1, 1, 30),     # donated 30 days ago
    ("Sakib", "Mahmud", "O+", (date.today() - timedelta(days=17 * 365)).isoformat(),
     "+8801710000019", 22.3590, 91.8010, 1, 1, 1, None),                                          # under 18 -> never matched
    ("Anika", "Rahman", "A+", "1998-08-08", "+8801710000021", 22.3500, 91.8300, 1, 1, 1, None),
    ("Farhan", "Kabir", "B+", "1995-01-21", "+8801710000022", 22.3900, 91.8100, 1, 1, 1, None),
    ("Tasnia", "Islam", "A-", "2001-06-06", "+8801710000023", 22.3700, 91.8650, 1, 1, 1, None),
    ("Nayeem", "Chowdhury", "O+", "1992-11-11", "+8801710000024", 22.3860, 91.8850, 1, 1, 1, None),  # near Evercare
    ("Lamia", "Noor", "O-", "1996-03-15", "+8801710000025", 22.3610, 91.8080, 1, 1, 1, None),
    # regular donors whose units fill the inventory (all donated recently -> not eligible yet)
    ("Rubel", "Mia", "O-", "1988-01-01", "+8801710000031", 22.3560, 91.8100, 1, 1, 1, None),
    ("Sadia", "Parvin", "A+", "1994-02-02", "+8801710000032", 22.3600, 91.8200, 1, 1, 1, None),
    ("Nabil", "Karim", "B-", "1993-03-03", "+8801710000033", 22.3650, 91.8300, 1, 1, 1, None),
    ("Mitu", "Das", "O+", "1997-04-04", "+8801710000034", 22.3700, 91.8100, 1, 1, 1, None),
    ("Habib", "Ullah", "A+", "1985-05-05", "+8801710000035", 22.3800, 91.8000, 1, 1, 1, None),
    ("Zahid", "Hasan", "O+", "1990-06-06", "+8801710000036", 22.3900, 91.8200, 1, 1, 1, None),
]

# donor phone -> (component, collected days ago, status, screened?)
EXTRA_UNITS = [
    ("+8801710000018", "RBC", 30, "Available"),
    ("+8801710000031", "Whole Blood", 20, "Available"),
    ("+8801710000032", "Whole Blood", 25, "Available"),
    ("+8801710000033", "RBC", 15, "Available"),
    ("+8801710000034", "Platelets", 3, "Available"),   # expires in 2 days
    ("+8801710000035", "Plasma", 40, "Available"),
    ("+8801710000036", "Whole Blood", 50, "Available"),  # already expired -> housekeeping discards it
]


def seed_demo(db):
    pw = svc.hash_password(config.DEMO_PASSWORD)
    # staff logins
    for email in ("admin@example.test", "lab@example.test", "staff@example.test"):
        db.execute("UPDATE SYSTEM_USER SET password_hash = %s WHERE email = %s", (pw, email))

    # extra donors. Under-18 donor is inserted directly to demo the age rule in matching.
    for first, last, grp, dob, phone, lat, lon, consent, optin, avail, last_days in EXTRA_DONORS:
        db.execute(
            "INSERT INTO DONOR (first_name, last_name, blood_group, dob, contact_number, address, city, latitude, "
            "longitude, location_consent, notification_opt_in, is_available, is_active, last_donation_date) "
            "VALUES (%s,%s,%s,%s,%s,'Demo area','Chattogram',%s,%s,%s,%s,%s,1,%s)",
            (first, last, grp, dob, phone, lat, lon, consent, optin, avail, d_ago(last_days) if last_days else None))

    # portal accounts: hospitals + every donor
    for h in db.query("SELECT hospital_id, email FROM HOSPITAL"):
        db.execute("INSERT INTO PORTAL_ACCOUNT (email, password_hash, account_type, hospital_id) VALUES (%s,%s,'HOSPITAL',%s)",
                   (h["email"], pw, h["hospital_id"]))
    for d in db.query("SELECT donor_id, first_name, last_name FROM DONOR ORDER BY donor_id"):
        base = d["first_name"].lower()
        email = f"{base}@example.test"
        n = 2
        while db.one("SELECT 1 AS x FROM PORTAL_ACCOUNT WHERE email = %s", (email,)):
            email = f"{base}{n}@example.test"
            n += 1
        db.execute("INSERT INTO PORTAL_ACCOUNT (email, password_hash, account_type, donor_id) VALUES (%s,%s,'DONOR',%s)",
                   (email, pw, d["donor_id"]))

    # extra inventory (screened + cleared by the lab technician, user_id 2)
    lab = db.one("SELECT user_id FROM SYSTEM_USER WHERE email = 'lab@example.test'")["user_id"]
    for phone, comp, days_ago, status in EXTRA_UNITS:
        donor = db.one("SELECT donor_id, blood_group FROM DONOR WHERE contact_number = %s", (phone,))
        coll = date.today() - timedelta(days=days_ago)
        exp = coll + timedelta(days=svc.SHELF_LIFE_DAYS[comp])
        _, uid = db.execute(
            "INSERT INTO BLOOD_UNIT (donor_id, component_type, blood_group, volume_ml, collection_date, expiration_date, status) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (donor["donor_id"], comp, donor["blood_group"], svc.DEFAULT_VOLUME_ML[comp], coll.isoformat(), exp.isoformat(), status))
        db.execute("INSERT INTO TESTING_SCREENING (unit_id, hiv_status, hep_b_status, hep_c_status, malaria_status, "
                   "overall_clearance, tested_by_user) VALUES (%s,'Negative','Negative','Negative','Negative',1,%s)", (uid, lab))

    # clean slate for the live demo: the audit log starts empty
    db.execute("DELETE FROM AUDIT_LOG")


def main():
    yes = "--yes" in sys.argv
    target = config.MYSQL_DATABASE if dbmod.IS_MYSQL else config.SQLITE_PATH
    print(f"Backend: {config.DB_BACKEND}   Target: {target}")
    if not yes:
        if input("This will ERASE and recreate the demo database. Type 'yes' to continue: ").strip().lower() != "yes":
            print("Cancelled.")
            return
    create_schema()
    db = dbmod.standalone()
    seed_demo(db)
    donors = db.one("SELECT COUNT(*) AS c FROM DONOR")["c"]
    units = db.one("SELECT COUNT(*) AS c FROM BLOOD_UNIT")["c"]
    db.close()
    print(f"Done. {donors} donors, {units} blood units loaded.")
    print(f"Demo password for every account: {config.DEMO_PASSWORD}")
    print("Start the app with:  python app.py")


if __name__ == "__main__":
    main()
