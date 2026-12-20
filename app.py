import os
import re
import sqlite3
from datetime import date, datetime

from flask import Flask, flash, g, redirect, render_template, request, url_for

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "db.sqlite3")  # created automatically on first run

app = Flask(__name__)
app.secret_key = "change-this-secret-key"

STATUSES = ["Pending", "Confirmed", "Cancelled"]
CATEGORIES = ["Beach", "Adventure", "Heritage", "Hill Station", "Wildlife", "City", "Pilgrimage"]
VIEWS = ("bookings", "destinations", "packages", "history")
PER_PAGE = 5
MAX_PERSONS = 20
MAX_DAYS = 60
MAX_PRICE = 1_000_000

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^[6-9]\d{9}$")                       # 10-digit Indian mobile
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z .'-]{1,59}$")         # person names
PLACE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 .,'&()-]{1,59}$")  # destination / package names

BOOKING_FROM = """FROM bookings b
                  JOIN destinations d ON d.id = b.destination_id
                  JOIN packages p ON p.id = b.package_id"""
BOOKING_COLS = "b.*, d.name AS destination, d.category AS category, p.name AS package"


# ---------------------------------------------------------------- database
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS destinations (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT NOT NULL UNIQUE,
            country       TEXT NOT NULL,
            category      TEXT NOT NULL,
            price_per_day INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS packages (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT NOT NULL UNIQUE,
            description   TEXT NOT NULL DEFAULT '',
            price_per_day INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bookings (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_name  TEXT NOT NULL,
            email          TEXT NOT NULL,
            phone          TEXT NOT NULL,
            destination_id INTEGER NOT NULL REFERENCES destinations(id) ON DELETE RESTRICT,
            package_id     INTEGER NOT NULL REFERENCES packages(id) ON DELETE RESTRICT,
            persons        INTEGER NOT NULL,
            start_date     TEXT NOT NULL,
            end_date       TEXT NOT NULL,
            days           INTEGER NOT NULL,
            total_cost     INTEGER NOT NULL,
            status         TEXT NOT NULL DEFAULT 'Pending',
            created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    if con.execute("SELECT COUNT(*) FROM destinations").fetchone()[0] == 0:
        con.executemany(
            "INSERT INTO destinations (name, country, category, price_per_day) VALUES (?,?,?,?)",
            [("Goa", "India", "Beach", 2500), ("Manali", "India", "Hill Station", 3000),
             ("Jaipur", "India", "Heritage", 2200), ("Jim Corbett", "India", "Wildlife", 2800),
             ("Rishikesh", "India", "Adventure", 2000), ("Varanasi", "India", "Pilgrimage", 1800),
             ("Mumbai", "India", "City", 3500)],
        )
    if con.execute("SELECT COUNT(*) FROM packages").fetchone()[0] == 0:
        con.executemany(
            "INSERT INTO packages (name, description, price_per_day) VALUES (?,?,?)",
            [("Budget", "Basic stay, local transport", 1000),
             ("Standard", "3-star hotel, breakfast, sightseeing", 2500),
             ("Luxury", "5-star stay, all meals, private cab, guided tours", 6000)],
        )
    con.commit()
    con.close()


init_db()


# -------------------------------------------------------------- validation
def normalize_phone(value):
    value = value.strip().replace(" ", "").replace("-", "")
    return value[3:] if value.startswith("+91") else value


def parse_price(value, errors, label):
    try:
        price = int(value)
        if not 1 <= price <= MAX_PRICE:
            raise ValueError
        return price
    except (TypeError, ValueError):
        errors.append(f"{label} must be a whole number between 1 and {MAX_PRICE:,}.")
        return value


def validate_booking(form, is_new=True):
    d = {
        "customer_name": form.get("customer_name", "").strip(),
        "email": form.get("email", "").strip().lower(),
        "phone": normalize_phone(form.get("phone", "")),
        "destination_id": form.get("destination_id", "").strip(),
        "package_id": form.get("package_id", "").strip(),
        "persons": form.get("persons", "").strip(),
        "start_date": form.get("start_date", "").strip(),
        "end_date": form.get("end_date", "").strip(),
        "status": form.get("status", "Pending").strip(),
    }
    errors = []
    db = get_db()

    if not NAME_RE.match(d["customer_name"]):
        errors.append("Customer name must be 2-60 letters (spaces, . ' - allowed).")
    if not EMAIL_RE.match(d["email"]):
        errors.append("Enter a valid email address (e.g. name@example.com).")
    if not PHONE_RE.match(d["phone"]):
        errors.append("Phone must be a valid 10-digit mobile number starting with 6-9.")

    dest = pkg = None
    if d["destination_id"].isdigit():
        dest = db.execute("SELECT * FROM destinations WHERE id = ?", (d["destination_id"],)).fetchone()
    if dest is None:
        errors.append("Please select a valid destination.")
    if d["package_id"].isdigit():
        pkg = db.execute("SELECT * FROM packages WHERE id = ?", (d["package_id"],)).fetchone()
    if pkg is None:
        errors.append("Please select a valid travel package.")
    if d["status"] not in STATUSES:
        errors.append("Invalid booking status.")

    persons = None
    try:
        persons = int(d["persons"])
        if not 1 <= persons <= MAX_PERSONS:
            raise ValueError
    except ValueError:
        errors.append(f"Number of persons must be between 1 and {MAX_PERSONS}.")

    days = None
    try:
        start = datetime.strptime(d["start_date"], "%Y-%m-%d").date()
        end = datetime.strptime(d["end_date"], "%Y-%m-%d").date()
        if is_new and start < date.today():
            errors.append("Travel start date cannot be in the past.")
        if end < start:
            errors.append("Travel end date cannot be before the start date.")
        else:
            days = (end - start).days + 1          # both dates are counted
            if days > MAX_DAYS:
                errors.append(f"Maximum trip length is {MAX_DAYS} days.")
    except ValueError:
        errors.append("Enter valid travel start and end dates.")

    if not errors:
        rate = dest["price_per_day"] + pkg["price_per_day"]   # per person, per day
        d.update(destination_id=dest["id"], package_id=pkg["id"], persons=persons,
                 days=days, rate=rate, total_cost=rate * persons * days)
    return d, errors


def validate_destination(form):
    d = {
        "name": form.get("name", "").strip(),
        "country": form.get("country", "").strip(),
        "category": form.get("category", "").strip(),
        "price_per_day": form.get("price_per_day", "").strip(),
    }
    errors = []
    if not PLACE_RE.match(d["name"]):
        errors.append("Destination name must be 2-60 characters and start with a letter.")
    if not PLACE_RE.match(d["country"]):
        errors.append("Country must be 2-60 characters and start with a letter.")
    if d["category"] not in CATEGORIES:
        errors.append("Please select a valid travel category.")
    d["price_per_day"] = parse_price(d["price_per_day"], errors, "Price per person per day")
    return d, errors


def validate_package(form):
    d = {
        "name": form.get("name", "").strip(),
        "description": form.get("description", "").strip(),
        "price_per_day": form.get("price_per_day", "").strip(),
    }
    errors = []
    if not PLACE_RE.match(d["name"]):
        errors.append("Package name must be 2-60 characters and start with a letter.")
    if len(d["description"]) > 200:
        errors.append("Description can be at most 200 characters.")
    d["price_per_day"] = parse_price(d["price_per_day"], errors, "Package price per person per day")
    return d, errors


# -------------------------------------------------------------- rendering
def render_index(view="bookings", form=None, edit_id=None):
    db = get_db()
    ctx = dict(
        view=view, statuses=STATUSES, categories=CATEGORIES, form=form or {},
        edit_id=edit_id, today=date.today().isoformat(), max_persons=MAX_PERSONS,
        args={}, page=1, total_pages=1, total_rows=0, bookings=[],
        q="", status="", f_dest=None, f_pkg=None,
        customer="", history=[], hist={},
    )
    ctx["destinations"] = db.execute(
        """SELECT d.*, (SELECT COUNT(*) FROM bookings b WHERE b.destination_id = d.id) AS booking_count
           FROM destinations d ORDER BY d.name"""
    ).fetchall()
    ctx["packages"] = db.execute(
        """SELECT p.*, (SELECT COUNT(*) FROM bookings b WHERE b.package_id = p.id) AS booking_count
           FROM packages p ORDER BY p.price_per_day"""
    ).fetchall()

    table = {"bookings": "bookings", "destinations": "destinations", "packages": "packages"}.get(view)
    if form is None and edit_id and table:
        row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (edit_id,)).fetchone()
        ctx["form"] = dict(row) if row else {}
        ctx["edit_id"] = edit_id if row else None

    if view == "bookings":
        q = request.args.get("q", "").strip()
        status = request.args.get("status", "").strip()
        f_dest = request.args.get("destination_id", type=int)
        f_pkg = request.args.get("package_id", type=int)
        try:
            page = max(int(request.args.get("page", 1)), 1)
        except ValueError:
            page = 1

        where, params = [], []
        if q:
            where.append("(b.customer_name LIKE ? OR b.email LIKE ? OR b.phone LIKE ? OR d.name LIKE ?)")
            params += [f"%{q}%"] * 4
        if status in STATUSES:
            where.append("b.status = ?")
            params.append(status)
        if f_dest:
            where.append("b.destination_id = ?")
            params.append(f_dest)
        if f_pkg:
            where.append("b.package_id = ?")
            params.append(f_pkg)
        clause = ("WHERE " + " AND ".join(where)) if where else ""

        total_rows = db.execute(f"SELECT COUNT(*) {BOOKING_FROM} {clause}", params).fetchone()[0]
        total_pages = max((total_rows + PER_PAGE - 1) // PER_PAGE, 1)
        page = min(page, total_pages)
        rows = db.execute(
            f"SELECT {BOOKING_COLS} {BOOKING_FROM} {clause} ORDER BY b.id DESC LIMIT ? OFFSET ?",
            params + [PER_PAGE, (page - 1) * PER_PAGE],
        ).fetchall()

        args = {k: v for k, v in (("q", q), ("status", status),
                                  ("destination_id", f_dest), ("package_id", f_pkg)) if v}
        ctx.update(bookings=rows, page=page, total_pages=total_pages, total_rows=total_rows,
                   q=q, status=status, f_dest=f_dest, f_pkg=f_pkg, args=args)

    elif view == "history":
        customer = request.args.get("customer", "").strip()
        ctx["customer"] = customer
        if customer:
            rows = db.execute(
                f"""SELECT {BOOKING_COLS} {BOOKING_FROM}
                    WHERE lower(b.email) = ? OR b.phone = ?
                    ORDER BY b.start_date DESC, b.id DESC""",
                (customer.lower(), normalize_phone(customer)),
            ).fetchall()
            ctx["history"] = rows
            ctx["hist"] = dict(
                total=len(rows),
                spent=sum(r["total_cost"] for r in rows if r["status"] == "Confirmed"),
                pending=sum(r["total_cost"] for r in rows if r["status"] == "Pending"),
                cancelled=sum(1 for r in rows if r["status"] == "Cancelled"),
            )
    return render_template("index.html", **ctx)


# ------------------------------------------------------------------ routes
@app.route("/")
def index():
    view = request.args.get("view", "bookings")
    if view not in VIEWS:
        view = "bookings"
    return render_index(view, edit_id=request.args.get("edit", type=int))


# ---- bookings
@app.route("/bookings/preview", methods=["POST"])
def preview():
    edit_id = request.form.get("edit_id", type=int)
    data, errors = validate_booking(request.form, is_new=edit_id is None)
    if errors:
        for e in errors:
            flash(e, "danger")
    else:
        flash(f"Estimated cost: ₹{data['rate']:,} per person/day x {data['persons']} person(s) "
              f"x {data['days']} day(s) = ₹{data['total_cost']:,}. Not saved yet.", "info")
    return render_index("bookings", form=data, edit_id=edit_id)


@app.route("/bookings/add", methods=["POST"])
def add_booking():
    data, errors = validate_booking(request.form, is_new=True)
    if errors:
        for e in errors:
            flash(e, "danger")
        return render_index("bookings", form=data)
    db = get_db()
    db.execute(
        """INSERT INTO bookings (customer_name, email, phone, destination_id, package_id, persons,
                                 start_date, end_date, days, total_cost, status)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (data["customer_name"], data["email"], data["phone"], data["destination_id"],
         data["package_id"], data["persons"], data["start_date"], data["end_date"],
         data["days"], data["total_cost"], data["status"]),
    )
    db.commit()
    flash(f"Booking added. Total cost: ₹{data['total_cost']:,} "
          f"({data['persons']} person(s), {data['days']} day(s)).", "success")
    return redirect(url_for("index", view="bookings"))


@app.route("/bookings/update/<int:booking_id>", methods=["POST"])
def update_booking(booking_id):
    data, errors = validate_booking(request.form, is_new=False)
    if errors:
        for e in errors:
            flash(e, "danger")
        return render_index("bookings", form=data, edit_id=booking_id)
    db = get_db()
    db.execute(
        """UPDATE bookings SET customer_name=?, email=?, phone=?, destination_id=?, package_id=?,
               persons=?, start_date=?, end_date=?, days=?, total_cost=?, status=? WHERE id=?""",
        (data["customer_name"], data["email"], data["phone"], data["destination_id"],
         data["package_id"], data["persons"], data["start_date"], data["end_date"],
         data["days"], data["total_cost"], data["status"], booking_id),
    )
    db.commit()
    flash(f"Booking #{booking_id} updated. New total: ₹{data['total_cost']:,}.", "success")
    return redirect(url_for("index", view="bookings"))


@app.route("/bookings/delete/<int:booking_id>", methods=["POST"])
def delete_booking(booking_id):
    db = get_db()
    db.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))
    db.commit()
    flash(f"Booking #{booking_id} deleted.", "warning")
    return redirect(url_for("index", view="bookings"))


# ---- destinations
@app.route("/destinations/add", methods=["POST"])
def add_destination():
    data, errors = validate_destination(request.form)
    if not errors:
        try:
            db = get_db()
            db.execute("INSERT INTO destinations (name, country, category, price_per_day) VALUES (?,?,?,?)",
                       (data["name"], data["country"], data["category"], data["price_per_day"]))
            db.commit()
            flash(f"Destination '{data['name']}' added.", "success")
            return redirect(url_for("index", view="destinations"))
        except sqlite3.IntegrityError:
            errors.append("A destination with this name already exists.")
    for e in errors:
        flash(e, "danger")
    return render_index("destinations", form=data)


@app.route("/destinations/update/<int:dest_id>", methods=["POST"])
def update_destination(dest_id):
    data, errors = validate_destination(request.form)
    if not errors:
        try:
            db = get_db()
            db.execute("UPDATE destinations SET name=?, country=?, category=?, price_per_day=? WHERE id=?",
                       (data["name"], data["country"], data["category"], data["price_per_day"], dest_id))
            db.commit()
            flash(f"Destination '{data['name']}' updated. Existing bookings keep their saved cost.", "success")
            return redirect(url_for("index", view="destinations"))
        except sqlite3.IntegrityError:
            errors.append("A destination with this name already exists.")
    for e in errors:
        flash(e, "danger")
    return render_index("destinations", form=data, edit_id=dest_id)


@app.route("/destinations/delete/<int:dest_id>", methods=["POST"])
def delete_destination(dest_id):
    db = get_db()
    used = db.execute("SELECT COUNT(*) FROM bookings WHERE destination_id = ?", (dest_id,)).fetchone()[0]
    if used:
        flash(f"Cannot delete: {used} booking(s) use this destination.", "danger")
    else:
        db.execute("DELETE FROM destinations WHERE id = ?", (dest_id,))
        db.commit()
        flash("Destination deleted.", "warning")
    return redirect(url_for("index", view="destinations"))


# ---- packages
@app.route("/packages/add", methods=["POST"])
def add_package():
    data, errors = validate_package(request.form)
    if not errors:
        try:
            db = get_db()
            db.execute("INSERT INTO packages (name, description, price_per_day) VALUES (?,?,?)",
                       (data["name"], data["description"], data["price_per_day"]))
            db.commit()
            flash(f"Package '{data['name']}' added.", "success")
            return redirect(url_for("index", view="packages"))
        except sqlite3.IntegrityError:
            errors.append("A package with this name already exists.")
    for e in errors:
        flash(e, "danger")
    return render_index("packages", form=data)


@app.route("/packages/update/<int:pkg_id>", methods=["POST"])
def update_package(pkg_id):
    data, errors = validate_package(request.form)
    if not errors:
        try:
            db = get_db()
            db.execute("UPDATE packages SET name=?, description=?, price_per_day=? WHERE id=?",
                       (data["name"], data["description"], data["price_per_day"], pkg_id))
            db.commit()
            flash(f"Package '{data['name']}' updated. Existing bookings keep their saved cost.", "success")
            return redirect(url_for("index", view="packages"))
        except sqlite3.IntegrityError:
            errors.append("A package with this name already exists.")
    for e in errors:
        flash(e, "danger")
    return render_index("packages", form=data, edit_id=pkg_id)


@app.route("/packages/delete/<int:pkg_id>", methods=["POST"])
def delete_package(pkg_id):
    db = get_db()
    used = db.execute("SELECT COUNT(*) FROM bookings WHERE package_id = ?", (pkg_id,)).fetchone()[0]
    if used:
        flash(f"Cannot delete: {used} booking(s) use this package.", "danger")
    else:
        db.execute("DELETE FROM packages WHERE id = ?", (pkg_id,))
        db.commit()
        flash("Package deleted.", "warning")
    return redirect(url_for("index", view="packages"))


# --------------------------------------------------------------- dashboard
@app.route("/dashboard")
def dashboard():
    db = get_db()
    summary = db.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(CASE WHEN status='Confirmed' THEN total_cost END), 0) AS revenue,
                  COALESCE(SUM(CASE WHEN status='Pending'   THEN total_cost END), 0) AS pending_value,
                  COALESCE(SUM(CASE WHEN status='Confirmed' THEN 1 END), 0) AS confirmed,
                  COALESCE(SUM(CASE WHEN status='Pending'   THEN 1 END), 0) AS pending,
                  COALESCE(SUM(CASE WHEN status='Cancelled' THEN 1 END), 0) AS cancelled,
                  COALESCE(SUM(CASE WHEN status!='Cancelled' THEN persons END), 0) AS travellers
           FROM bookings"""
    ).fetchone()

    popular = db.execute(
        """SELECT d.name, COUNT(*) AS cnt,
                  COALESCE(SUM(CASE WHEN b.status='Confirmed' THEN b.total_cost END), 0) AS revenue
           FROM bookings b JOIN destinations d ON d.id = b.destination_id
           WHERE b.status != 'Cancelled'
           GROUP BY d.id ORDER BY cnt DESC, d.name LIMIT 5"""
    ).fetchall()

    cats = db.execute(
        """SELECT d.category, COUNT(*) AS cnt
           FROM bookings b JOIN destinations d ON d.id = b.destination_id
           WHERE b.status != 'Cancelled' GROUP BY d.category ORDER BY cnt DESC"""
    ).fetchall()

    monthly = db.execute(
        """SELECT substr(start_date, 1, 7) AS month, SUM(total_cost) AS revenue
           FROM bookings WHERE status = 'Confirmed' GROUP BY month ORDER BY month"""
    ).fetchall()

    status_counts = [summary["confirmed"], summary["pending"], summary["cancelled"]]

    return render_template(
        "dashboard.html", summary=summary, popular=popular,
        pop_labels=[r["name"] for r in popular], pop_counts=[r["cnt"] for r in popular],
        cat_labels=[r["category"] for r in cats], cat_counts=[r["cnt"] for r in cats],
        month_labels=[r["month"] for r in monthly], month_revenue=[r["revenue"] for r in monthly],
        status_labels=["Confirmed", "Pending", "Cancelled"], status_counts=status_counts,
    )


if __name__ == "__main__":
    app.run(debug=True)