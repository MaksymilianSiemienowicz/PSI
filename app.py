from __future__ import annotations

import io
import os
import re
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from bson import ObjectId
from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect
from gridfs import GridFS
from PIL import Image, UnidentifiedImageError
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename


MAX_IMAGE_BYTES = int(os.getenv("MAX_IMAGE_MB", "5")) * 1024 * 1024
ALLOWED_IMAGE_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
CATEGORIES = {
    "elektronika": "Elektronika",
    "dom": "Dom i AGD",
    "ubrania": "Ubrania i obuwie",
    "inne": "Inne",
}
TERM_LABELS = {
    "return": "Zwrot",
    "complaint": "Rękojmia",
    "warranty": "Gwarancja",
    "insurance": "Ubezpieczenie",
}


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY", "zwrotnik-local-dev-change-before-sharing"),
        MAX_CONTENT_LENGTH=MAX_IMAGE_BYTES + 128 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        WTF_CSRF_TIME_LIMIT=3600,
    )
    CSRFProtect(app)

    mongo = MongoClient(
        os.getenv("MONGO_URI", "mongodb://localhost:27017/zwrotnik"),
        serverSelectionTimeoutMS=8000,
        connectTimeoutMS=8000,
    )
    db = mongo.get_default_database()
    mongo.admin.command("ping")
    db.users.create_index("username", unique=True)
    db.purchases.create_index([("owner_id", 1), ("purchase_date", -1)])
    db.purchases.create_index([("owner_id", 1), ("return_deadline", 1)])
    app.extensions["mongo"] = mongo
    app.extensions["db"] = db
    app.extensions["uploads"] = GridFS(db, collection="uploads")

    @app.before_request
    def load_user() -> None:
        user_id = session.get("user_id")
        g.user = None
        if user_id:
            try:
                g.user = db.users.find_one({"_id": ObjectId(user_id)})
            except Exception:
                session.clear()

    @app.context_processor
    def inject_template_helpers() -> dict:
        return {"current_user": g.get("user"), "money": format_money, "category_names": CATEGORIES}

    @app.template_filter("date_pl")
    def date_pl(value: str | None) -> str:
        if not value:
            return "—"
        try:
            return date.fromisoformat(value).strftime("%d.%m.%Y")
        except (TypeError, ValueError):
            return "—"

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not g.user:
                flash("Zaloguj się, aby przejść dalej.", "info")
                return redirect(url_for("login"))
            return view(*args, **kwargs)

        return wrapped

    def user_object_id() -> ObjectId:
        return g.user["_id"]

    def owner_purchase(purchase_id: str) -> dict:
        if not ObjectId.is_valid(purchase_id):
            abort(404)
        purchase = db.purchases.find_one({"_id": ObjectId(purchase_id), "owner_id": user_object_id()})
        if not purchase:
            abort(404)
        return purchase

    def store_image(file_storage, kind: str) -> ObjectId | None:
        if not file_storage or not file_storage.filename:
            return None
        raw = file_storage.read(MAX_IMAGE_BYTES + 1)
        file_storage.stream.seek(0)
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError(f"Zdjęcie może mieć maksymalnie {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
        if not raw:
            raise ValueError("Wybrany plik jest pusty.")
        try:
            with Image.open(io.BytesIO(raw)) as image:
                image.verify()
                image_format = image.format
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise ValueError("Wybierz prawidłowe zdjęcie w formacie JPG, PNG lub WebP.")
        if image_format not in ALLOWED_IMAGE_FORMATS:
            raise ValueError("Dozwolone formaty zdjęć to JPG, PNG i WebP.")
        filename = secure_filename(file_storage.filename) or f"{kind}.{image_format.lower()}"
        metadata = {"owner_id": str(user_object_id()), "kind": kind, "content_type": ALLOWED_IMAGE_FORMATS[image_format]}
        return app.extensions["uploads"].put(
            raw,
            filename=filename,
            content_type=ALLOWED_IMAGE_FORMATS[image_format],
            metadata=metadata,
        )

    def delete_upload(file_id: ObjectId | None) -> None:
        if file_id:
            try:
                app.extensions["uploads"].delete(file_id)
            except Exception:
                app.logger.exception("Nie udało się usunąć zdjęcia z GridFS")

    def serve_upload(file_id: ObjectId | None, kind: str):
        if not file_id:
            abort(404)
        try:
            uploaded = app.extensions["uploads"].get(file_id)
        except Exception:
            abort(404)
        metadata = uploaded.metadata or {}
        if metadata.get("owner_id") != str(user_object_id()) or metadata.get("kind") != kind:
            abort(404)
        response = send_file(
            io.BytesIO(uploaded.read()),
            mimetype=metadata.get("content_type", "application/octet-stream"),
            download_name=uploaded.filename,
            max_age=300,
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def parse_price(value: str) -> int:
        try:
            normalized = value.strip().replace(" ", "").replace(",", ".")
            cents = round(float(normalized) * 100)
        except (TypeError, ValueError):
            raise ValueError("Podaj prawidłową cenę.")
        if cents < 0 or cents > 100_000_000:
            raise ValueError("Cena musi mieścić się w zakresie 0–1 000 000 zł.")
        return cents

    def parse_date(value: str, label: str, optional: bool = False, allow_future: bool = False) -> str | None:
        if optional and not value:
            return None
        try:
            parsed = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError(f"Podaj prawidłową datę: {label.lower()}.")
        if not allow_future and parsed > date.today() + timedelta(days=1):
            raise ValueError(f"Data „{label}” nie może być w przyszłości.")
        return parsed.isoformat()

    def add_months(value: date, months: int) -> date:
        month_index = value.month - 1 + months
        year = value.year + month_index // 12
        month = month_index % 12 + 1
        day = min(value.day, [31, 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28,
                              31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1])
        return date(year, month, day)

    def form_purchase_data(existing: dict | None = None) -> dict:
        title = request.form.get("title", "").strip()
        store = request.form.get("store", "").strip()
        if not title or len(title) > 100:
            raise ValueError("Nazwa produktu jest wymagana i może mieć maksymalnie 100 znaków.")
        if not store or len(store) > 100:
            raise ValueError("Podaj sklep (maksymalnie 100 znaków).")
        category = request.form.get("category", "inne")
        if category not in CATEGORIES:
            category = "inne"
        purchased_at = parse_date(request.form.get("purchase_date", ""), "data zakupu")
        try:
            return_days = int(request.form.get("return_days", "14"))
        except ValueError:
            raise ValueError("Termin zwrotu musi być liczbą dni.")
        if return_days < 0 or return_days > 365:
            raise ValueError("Termin zwrotu musi mieścić się w zakresie 0–365 dni.")
        warranty = parse_date(request.form.get("warranty_deadline", ""), "gwarancja", optional=True, allow_future=True)
        insurance = parse_date(request.form.get("insurance_deadline", ""), "ubezpieczenie", optional=True, allow_future=True)
        note = request.form.get("note", "").strip()
        if len(note) > 1500:
            raise ValueError("Notatka może mieć maksymalnie 1500 znaków.")
        purchased_date = date.fromisoformat(purchased_at)
        return {
            "title": title,
            "store": store,
            "category": category,
            "price_cents": parse_price(request.form.get("price", "")),
            "purchase_date": purchased_at,
            "return_days": return_days,
            "return_deadline": (purchased_date + timedelta(days=return_days)).isoformat(),
            "complaint_deadline": add_months(purchased_date, 24).isoformat(),
            "warranty_deadline": warranty,
            "insurance_deadline": insurance,
            "note": note,
            "updated_at": datetime.now(timezone.utc),
        }

    def purchase_deadlines(purchase: dict, include_past: bool = False) -> list[dict]:
        today = date.today()
        dates = [
            ("return", purchase.get("return_deadline")),
            ("complaint", purchase.get("complaint_deadline")),
            ("warranty", purchase.get("warranty_deadline")),
            ("insurance", purchase.get("insurance_deadline")),
        ]
        result = []
        for key, raw_date in dates:
            if not raw_date:
                continue
            try:
                deadline = date.fromisoformat(raw_date)
            except ValueError:
                continue
            days_left = (deadline - today).days
            if days_left < 0 and not include_past:
                continue
            result.append({"key": key, "label": TERM_LABELS[key], "date": raw_date, "days_left": days_left})
        return sorted(result, key=lambda item: item["date"])

    def purchase_view(purchase: dict) -> dict:
        view = dict(purchase)
        view["id"] = str(purchase["_id"])
        view["deadline_list"] = purchase_deadlines(purchase, include_past=True)
        active = [item for item in view["deadline_list"] if item["days_left"] >= 0]
        view["next_deadline"] = active[0] if active else None
        view["receipt_id"] = str(purchase["receipt_id"]) if purchase.get("receipt_id") else None
        return view

    @app.get("/healthz")
    def healthz():
        mongo.admin.command("ping")
        return jsonify(status="ok", database="ok")

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if g.user:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            display_name = request.form.get("display_name", "").strip()
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            confirm = request.form.get("confirm_password", "")
            if not display_name or len(display_name) > 60:
                flash("Podaj imię lub nazwę (maksymalnie 60 znaków).", "error")
            elif not re.fullmatch(r"[a-z0-9._-]{3,32}", username):
                flash("Login musi mieć 3–32 znaki: litery, cyfry, kropki, myślniki lub podkreślenia.", "error")
            elif len(password) < 10:
                flash("Hasło musi mieć co najmniej 10 znaków.", "error")
            elif password != confirm:
                flash("Hasła nie są takie same.", "error")
            else:
                try:
                    result = db.users.insert_one({
                        "username": username,
                        "display_name": display_name,
                        "password_hash": generate_password_hash(password),
                        "avatar_id": None,
                        "created_at": datetime.now(timezone.utc),
                    })
                except DuplicateKeyError:
                    flash("Ten login jest już zajęty.", "error")
                else:
                    session.clear()
                    session["user_id"] = str(result.inserted_id)
                    flash("Konto gotowe. Dodaj pierwszy zakup.", "success")
                    return redirect(url_for("dashboard"))
        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            user = db.users.find_one({"username": username})
            if not user or not check_password_hash(user["password_hash"], password):
                flash("Nieprawidłowy login lub hasło.", "error")
            else:
                session.clear()
                session["user_id"] = str(user["_id"])
                flash(f"Miło Cię widzieć, {user['display_name']}!", "success")
                return redirect(url_for("dashboard"))
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        flash("Wylogowano.", "info")
        return redirect(url_for("login"))

    @app.get("/")
    @login_required
    def dashboard():
        purchases = list(db.purchases.find({"owner_id": user_object_id()}))
        cards = [purchase_view(purchase) for purchase in purchases]
        cards.sort(key=lambda item: item["next_deadline"]["date"] if item["next_deadline"] else "9999-12-31")
        today = date.today()
        active_deadlines = []
        for item in cards:
            for deadline in item["deadline_list"]:
                if 0 <= deadline["days_left"] <= 30:
                    active_deadlines.append({**deadline, "purchase": item})
        active_deadlines.sort(key=lambda item: item["date"])
        due_30 = len(active_deadlines)
        return render_template(
            "dashboard.html",
            purchases=cards[:5],
            total=len(cards),
            due_30=due_30,
            receipt_count=sum(1 for item in cards if item.get("receipt_id")),
            upcoming=active_deadlines[:6],
            today=today.isoformat(),
        )

    @app.get("/purchases")
    @login_required
    def purchases():
        query = request.args.get("q", "").strip()[:80]
        criteria = {"owner_id": user_object_id()}
        if query:
            escaped = re.escape(query)
            criteria["$or"] = [
                {"title": {"$regex": escaped, "$options": "i"}},
                {"store": {"$regex": escaped, "$options": "i"}},
            ]
        items = [purchase_view(purchase) for purchase in db.purchases.find(criteria).sort("purchase_date", -1)]
        return render_template("purchases.html", purchases=items, query=query)

    @app.route("/purchases/new", methods=["GET", "POST"])
    @login_required
    def new_purchase():
        form_data = request.form.to_dict() if request.method == "POST" else {}
        if request.method == "POST":
            try:
                data = form_purchase_data()
                image = store_image(request.files.get("receipt"), "receipt")
                data.update({
                    "owner_id": user_object_id(),
                    "receipt_id": image,
                    "created_at": datetime.now(timezone.utc),
                })
                result = db.purchases.insert_one(data)
            except ValueError as error:
                flash(str(error), "error")
            else:
                flash("Zakup został zapisany.", "success")
                return redirect(url_for("purchase_detail", purchase_id=str(result.inserted_id)))
        return render_template("purchase_form.html", mode="new", purchase=form_data, today=date.today().isoformat())

    @app.route("/purchases/<purchase_id>/edit", methods=["GET", "POST"])
    @login_required
    def edit_purchase(purchase_id: str):
        purchase = owner_purchase(purchase_id)
        form_data = request.form.to_dict() if request.method == "POST" else purchase
        if request.method == "POST":
            try:
                data = form_purchase_data(purchase)
                new_receipt = store_image(request.files.get("receipt"), "receipt")
            except ValueError as error:
                flash(str(error), "error")
            else:
                if new_receipt:
                    delete_upload(purchase.get("receipt_id"))
                    data["receipt_id"] = new_receipt
                data["owner_id"] = user_object_id()
                data["created_at"] = purchase["created_at"]
                db.purchases.find_one_and_update(
                    {"_id": purchase["_id"], "owner_id": user_object_id()},
                    {"$set": data},
                    return_document=ReturnDocument.AFTER,
                )
                flash("Zmiany zostały zapisane.", "success")
                return redirect(url_for("purchase_detail", purchase_id=purchase_id))
        return render_template("purchase_form.html", mode="edit", purchase=form_data, saved_purchase=purchase, today=date.today().isoformat())

    @app.get("/purchases/<purchase_id>")
    @login_required
    def purchase_detail(purchase_id: str):
        purchase = purchase_view(owner_purchase(purchase_id))
        return render_template("purchase_detail.html", purchase=purchase)

    @app.post("/purchases/<purchase_id>/delete")
    @login_required
    def delete_purchase(purchase_id: str):
        purchase = owner_purchase(purchase_id)
        delete_upload(purchase.get("receipt_id"))
        db.purchases.delete_one({"_id": purchase["_id"], "owner_id": user_object_id()})
        flash("Zakup został usunięty.", "success")
        return redirect(url_for("purchases"))

    @app.get("/purchases/<purchase_id>/receipt")
    @login_required
    def purchase_receipt(purchase_id: str):
        purchase = owner_purchase(purchase_id)
        return serve_upload(purchase.get("receipt_id"), "receipt")

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        if request.method == "POST":
            display_name = request.form.get("display_name", "").strip()
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            try:
                if not display_name or len(display_name) > 60:
                    raise ValueError("Podaj nazwę (maksymalnie 60 znaków).")
                if new_password:
                    if not check_password_hash(g.user["password_hash"], current_password):
                        raise ValueError("Obecne hasło jest nieprawidłowe.")
                    if len(new_password) < 10:
                        raise ValueError("Nowe hasło musi mieć co najmniej 10 znaków.")
                new_avatar = store_image(request.files.get("avatar"), "avatar")
            except ValueError as error:
                flash(str(error), "error")
            else:
                changes = {"display_name": display_name, "updated_at": datetime.now(timezone.utc)}
                if new_password:
                    changes["password_hash"] = generate_password_hash(new_password)
                if new_avatar:
                    delete_upload(g.user.get("avatar_id"))
                    changes["avatar_id"] = new_avatar
                db.users.update_one({"_id": user_object_id()}, {"$set": changes})
                flash("Profil został zaktualizowany.", "success")
                return redirect(url_for("profile"))
        return render_template("profile.html")

    @app.get("/profile/avatar")
    @login_required
    def profile_avatar():
        return serve_upload(g.user.get("avatar_id"), "avatar")

    @app.errorhandler(413)
    def request_too_large(_error):
        flash(f"Plik jest za duży. Maksymalny rozmiar zdjęcia to {MAX_IMAGE_BYTES // (1024 * 1024)} MB.", "error")
        return redirect(request.referrer or url_for("dashboard")), 303

    @app.errorhandler(404)
    def not_found(_error):
        return render_template("not_found.html"), 404

    return app


def format_money(cents: int | None) -> str:
    return f"{(cents or 0) / 100:,.2f}".replace(",", " ").replace(".", ",") + " zł"


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False)
