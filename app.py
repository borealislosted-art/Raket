import json
import os
import secrets
import sqlite3
import uuid
from datetime import date
from functools import wraps
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from flask import (
    Flask, abort, current_app, flash, g, jsonify, redirect, render_template, request,
    session, url_for,
)
from PIL import Image, UnidentifiedImageError
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash, generate_password_hash


BASE_DIR = Path(__file__).resolve().parent
ALLOWED_IMAGE_TYPES = {
    ".jpg": ("JPEG", (b"\xff\xd8\xff",)),
    ".jpeg": ("JPEG", (b"\xff\xd8\xff",)),
    ".png": ("PNG", (b"\x89PNG\r\n\x1a\n",)),
    ".webp": ("WEBP", (b"RIFF",)),
}
SLOTS = ("main", "side", "drink")
SLOT_LABELS = {"main": "Plat", "side": "Accompagnement", "drink": "Boisson"}


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("RAKET_SECRET_KEY", secrets.token_hex(32)),
        DATABASE=os.environ.get("RAKET_DATABASE", str(BASE_DIR / "raket.sqlite3")),
        MAX_CONTENT_LENGTH=3 * 1024 * 1024,
        UPLOAD_FOLDER=str(BASE_DIR / "static" / "uploads"),
        WTF_CSRF_TIME_LIMIT=None,
    )
    if test_config:
        app.config.update(test_config)
    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)
    CSRFProtect(app)

    @app.teardown_appcontext
    def close_db(_error=None):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.cli.command("init-db")
    def init_db_command():
        init_db()
        print("Base de données initialisée.")

    @app.cli.command("create-admin")
    def create_admin_command():
        import getpass

        username = input("Nom d'utilisateur admin : ").strip()
        password = getpass.getpass("Mot de passe : ")
        confirmation = getpass.getpass("Confirmer le mot de passe : ")
        if len(username) < 3 or len(password) < 12:
            raise SystemExit("Nom d'utilisateur (3 caractères) ou mot de passe (12 caractères) trop court.")
        if password != confirmation:
            raise SystemExit("Les mots de passe ne correspondent pas.")
        try:
            get_db().execute(
                "INSERT INTO admins (username, password_hash) VALUES (?, ?)",
                (username, generate_password_hash(password)),
            )
            get_db().commit()
        except sqlite3.IntegrityError as exc:
            raise SystemExit("Ce nom d'utilisateur existe déjà.") from exc
        print("Compte admin créé.")

    @app.template_filter("money")
    def money(cents):
        return f"{cents // 100},{cents % 100:02d} €"

    @app.context_processor
    def inject_admin():
        return {"is_admin": bool(session.get("admin_id"))}

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("admin_id"):
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)
        return wrapped

    def order_items_for(order_id):
        rows = get_db().execute(
            """SELECT name_snapshot, quantity, unit_price_cents, choices_json
               FROM order_items WHERE order_id = ? ORDER BY id""",
            (order_id,),
        ).fetchall()
        return [
            {
                **dict(row),
                "details": json.loads(row["choices_json"]),
            }
            for row in rows
        ]

    def get_active_product(product_id):
        product = get_db().execute(
            """SELECT p.*, c.name AS category_name FROM products p
               JOIN categories c ON c.id = p.category_id
               WHERE p.id = ? AND p.active = 1 AND c.active = 1""",
            (product_id,),
        ).fetchone()
        if product is None or product["sold_out"]:
            abort(400, "Ce produit est indisponible.")
        return product

    def build_cart_line(product_id, quantity, removed, selections):
        if not isinstance(quantity, int) or quantity < 1 or quantity > 20:
            abort(400, "Quantité invalide.")
        product = get_active_product(product_id)
        db = get_db()
        if product["is_menu"]:
            components = db.execute(
                """SELECT mc.id, mc.slot, mc.category_id FROM menu_components mc
                   WHERE mc.menu_product_id = ? ORDER BY mc.id""",
                (product_id,),
            ).fetchall()
            if len(components) != 3 or {row["slot"] for row in components} != set(SLOTS):
                abort(400, "Composition de menu incorrecte.")
            if not isinstance(selections, dict) or set(selections) != set(SLOTS):
                abort(400, "Choisissez un plat, un accompagnement et une boisson.")
            choice_names = {}
            surcharge_total = 0
            for component in components:
                try:
                    chosen_id = int(selections[component["slot"]])
                except (TypeError, ValueError):
                    abort(400, "Choix de menu invalide.")
                option = db.execute(
                    """SELECT p.id, p.name, p.price_cents, ms.surcharge_cents
                       FROM menu_surcharges ms JOIN products p ON p.id = ms.product_id
                       WHERE ms.menu_component_id = ? AND p.id = ? AND p.category_id = ?
                         AND p.active = 1 AND p.sold_out = 0""",
                    (component["id"], chosen_id, component["category_id"]),
                ).fetchone()
                if option is None:
                    abort(400, "Choix de menu indisponible ou incorrect.")
                choice_names[component["slot"]] = {
                    "id": option["id"], "name": option["name"]
                }
                surcharge_total += option["surcharge_cents"]
            personalization_product_id = choice_names["main"]["id"]
        else:
            if selections:
                abort(400, "Ce produit ne possède pas de composition de menu.")
            choice_names = {}
            surcharge_total = 0
            personalization_product_id = product_id
        if not isinstance(removed, list):
            abort(400, "Personnalisation invalide.")
        available_ingredients = {
            row["id"]: row["name"] for row in db.execute(
                """SELECT i.id, i.name FROM product_ingredients pi
                   JOIN ingredients i ON i.id = pi.ingredient_id
                   WHERE pi.product_id = ? AND i.active = 1""",
                (personalization_product_id,),
            )
        }
        try:
            removed_ids = {int(item) for item in removed}
        except (TypeError, ValueError):
            abort(400, "Personnalisation invalide.")
        if not removed_ids.issubset(available_ingredients):
            abort(400, "Ingrédient invalide.")
        removed_names = [available_ingredients[i] for i in sorted(removed_ids)]
        unit_price = product["price_cents"] + surcharge_total
        return {
            "product_id": product["id"],
            "name": product["name"],
            "quantity": quantity,
            "unit_price_cents": unit_price,
            "removed": removed_names,
            "choices": choice_names,
        }

    def current_cart():
        cart = session.get("cart", [])
        if not isinstance(cart, list):
            return []
        return cart

    def cart_total(cart):
        return sum(line["unit_price_cents"] * line["quantity"] for line in cart)

    @app.get("/")
    def kiosk_home():
        return render_template("kiosk/home.html")

    @app.post("/order/type")
    def choose_order_type():
        order_type = request.form.get("order_type")
        if order_type not in ("dine_in", "takeaway"):
            abort(400, "Type de commande invalide.")
        session["order_type"] = order_type
        session["cart"] = []
        session["idempotency_key"] = str(uuid.uuid4())
        return redirect(url_for("kiosk_menu"))

    @app.get("/menu")
    def kiosk_menu():
        if session.get("order_type") not in ("dine_in", "takeaway"):
            return redirect(url_for("kiosk_home"))
        categories = get_db().execute(
            "SELECT * FROM categories WHERE active = 1 ORDER BY sort_order, name"
        ).fetchall()
        products = get_db().execute(
            """SELECT p.*, c.name AS category_name FROM products p
               JOIN categories c ON c.id = p.category_id
               WHERE p.active = 1 AND c.active = 1 ORDER BY c.sort_order, p.name"""
        ).fetchall()
        ingredients = {
            row["id"]: get_db().execute(
                """SELECT i.id, i.name FROM product_ingredients pi
                   JOIN ingredients i ON i.id = pi.ingredient_id
                   WHERE pi.product_id = ? AND i.active = 1 ORDER BY i.name""",
                (row["id"],),
            ).fetchall()
            for row in products
        }
        components = {}
        for product in products:
            if product["is_menu"]:
                components[product["id"]] = {
                    row["slot"]: get_db().execute(
                        """SELECT p.id, p.name, ms.surcharge_cents FROM menu_components mc
                           JOIN menu_surcharges ms ON ms.menu_component_id = mc.id
                           JOIN products p ON p.id = ms.product_id
                           WHERE mc.menu_product_id = ? AND mc.slot = ?
                             AND p.active = 1 AND p.sold_out = 0 ORDER BY p.name""",
                        (product["id"], row["slot"]),
                    ).fetchall()
                    for row in get_db().execute(
                        "SELECT slot FROM menu_components WHERE menu_product_id = ?",
                        (product["id"],),
                    ).fetchall()
                }
        return render_template(
            "kiosk/menu.html", categories=categories, products=products,
            ingredients=ingredients, components=components, slots=SLOTS,
            slot_labels=SLOT_LABELS, cart=current_cart(), total=cart_total(current_cart()),
        )

    @app.post("/cart/add")
    def cart_add():
        if session.get("order_type") not in ("dine_in", "takeaway"):
            return redirect(url_for("kiosk_home"))
        try:
            product_id = int(request.form.get("product_id", ""))
            quantity = int(request.form.get("quantity", "1"))
        except ValueError:
            abort(400, "Produit ou quantité invalide.")
        removed = request.form.getlist("removed")
        selections = {
            slot: request.form.get(f"choice_{slot}")
            for slot in SLOTS if request.form.get(f"choice_{slot}") is not None
        }
        line = build_cart_line(product_id, quantity, removed, selections)
        cart = current_cart()
        cart.append(line)
        session["cart"] = cart
        return redirect(url_for("kiosk_menu") + "#panier")

    @app.post("/cart/update")
    def cart_update():
        cart = current_cart()
        try:
            index = int(request.form.get("index", ""))
            quantity = int(request.form.get("quantity", ""))
        except ValueError:
            abort(400, "Quantité invalide.")
        if not 0 <= index < len(cart):
            abort(400, "Article invalide.")
        if quantity == 0:
            cart.pop(index)
        elif 1 <= quantity <= 20:
            cart[index]["quantity"] = quantity
        else:
            abort(400, "Quantité invalide.")
        session["cart"] = cart
        return redirect(url_for("kiosk_menu") + "#panier")

    @app.post("/cart/clear")
    def cart_clear():
        session.pop("cart", None)
        session.pop("order_type", None)
        session.pop("idempotency_key", None)
        return redirect(url_for("kiosk_home"))

    @app.get("/checkout")
    def checkout():
        cart = current_cart()
        if not cart:
            return redirect(url_for("kiosk_menu"))
        return render_template("kiosk/checkout.html", total=cart_total(cart))

    @app.post("/checkout")
    def place_order():
        cart = current_cart()
        if not cart:
            abort(400, "Le panier est vide.")
        payment_method = request.form.get("payment_method")
        if payment_method not in ("card", "counter"):
            abort(400, "Mode de paiement invalide.")
        db = get_db()
        key = session.get("idempotency_key")
        if not key:
            key = str(uuid.uuid4())
            session["idempotency_key"] = key
        existing = db.execute(
            "SELECT order_number FROM orders WHERE idempotency_key = ?", (key,)
        ).fetchone()
        if existing:
            session.pop("cart", None)
            return redirect(url_for("order_confirmation", order_number=existing["order_number"]))
        verified = []
        for line in cart:
            product = get_active_product(int(line["product_id"]))
            removed_names = line.get("removed", [])
            choices_data = line.get("choices", {})
            if not isinstance(choices_data, dict):
                abort(400, "Choix de menu invalides.")
            if product["is_menu"]:
                main_choice = choices_data.get("main")
                if not isinstance(main_choice, dict):
                    abort(400, "Choix de menu invalides.")
                try:
                    personalization_product_id = int(main_choice.get("id"))
                except (TypeError, ValueError):
                    abort(400, "Choix de menu invalides.")
            else:
                personalization_product_id = product["id"]
            available_names = {
                row["name"] for row in db.execute(
                    """SELECT i.name FROM product_ingredients pi
                       JOIN ingredients i ON i.id = pi.ingredient_id
                       WHERE pi.product_id = ? AND i.active = 1""",
                    (personalization_product_id,),
                )
            }
            if not isinstance(removed_names, list) or not set(removed_names).issubset(available_names):
                abort(400, "Personnalisation invalide.")
            try:
                selections = {
                    slot: choices_data.get(slot, {}).get("id")
                    for slot in SLOTS
                } if product["is_menu"] else {}
            except AttributeError:
                abort(400, "Choix de menu invalides.")
            checked = build_cart_line(
                product["id"], line.get("quantity"),
                [get_ingredient_id(personalization_product_id, name) for name in removed_names],
                selections,
            )
            verified.append(checked)
        total = cart_total(verified)
        status = "preparing" if payment_method == "card" else "awaiting_payment"
        try:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                """INSERT INTO orders
                   (order_number, idempotency_key, order_type, payment_method, status,
                    total_cents, paid_at)
                   VALUES ((SELECT COALESCE(MAX(order_number), 1000) + 1 FROM orders),
                           ?, ?, ?, ?, ?, CASE WHEN ? = 'card' THEN datetime('now') ELSE NULL END)""",
                (key, session["order_type"], payment_method, status, total, payment_method),
            )
            order_id = cursor.lastrowid
            order_number = db.execute(
                "SELECT order_number FROM orders WHERE id = ?", (order_id,)
            ).fetchone()["order_number"]
            for line in verified:
                db.execute(
                    """INSERT INTO order_items
                       (order_id, product_id, name_snapshot, quantity, unit_price_cents,
                        choices_json, line_total_cents)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        order_id, line["product_id"], line["name"], line["quantity"],
                        line["unit_price_cents"],
                        json.dumps(
                            {"choices": line["choices"], "removed": line["removed"]},
                            ensure_ascii=False,
                        ),
                        line["unit_price_cents"] * line["quantity"],
                    ),
                )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            existing = db.execute(
                "SELECT order_number FROM orders WHERE idempotency_key = ?", (key,)
            ).fetchone()
            if existing is None:
                raise
            order_number = existing["order_number"]
        session.pop("cart", None)
        session.pop("idempotency_key", None)
        return redirect(url_for("order_confirmation", order_number=order_number))

    @app.get("/orders/<int:order_number>")
    def order_confirmation(order_number):
        order = get_db().execute(
            "SELECT * FROM orders WHERE order_number = ?", (order_number,)
        ).fetchone()
        if order is None:
            abort(404)
        return render_template("kiosk/confirmation.html", order=order)

    @app.get("/login")
    def login():
        return render_template("auth/login.html")

    @app.post("/login")
    def login_post():
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        admin = get_db().execute(
            "SELECT * FROM admins WHERE username = ?", (username,)
        ).fetchone()
        if admin is None or not check_password_hash(admin["password_hash"], password):
            flash("Identifiants incorrects.", "error")
            return render_template("auth/login.html"), 401
        session.clear()
        session["admin_id"] = admin["id"]
        next_url = request.args.get("next", "")
        parsed_next = urlsplit(next_url)
        if parsed_next.scheme or parsed_next.netloc or not parsed_next.path.startswith("/"):
            next_url = url_for("admin_dashboard")
        return redirect(next_url)

    @app.post("/logout")
    @admin_required
    def logout():
        session.clear()
        return redirect(url_for("kiosk_home"))

    @app.get("/admin")
    @admin_required
    def admin_dashboard():
        db = get_db()
        today = date.today().isoformat()
        totals = db.execute(
            """SELECT payment_method, COUNT(*) AS order_count,
                      COALESCE(SUM(total_cents), 0) AS total_cents
               FROM orders WHERE date(created_at) = ? AND status != 'cancelled'
                 AND paid_at IS NOT NULL GROUP BY payment_method""",
            (today,),
        ).fetchall()
        orders = db.execute(
            "SELECT * FROM orders ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
        return render_template("admin/dashboard.html", totals=totals, orders=orders, today=today)

    @app.get("/admin/catalog")
    @admin_required
    def admin_catalog():
        db = get_db()
        categories = db.execute("SELECT * FROM categories ORDER BY sort_order, name").fetchall()
        products = db.execute(
            """SELECT p.*, c.name AS category_name FROM products p
               JOIN categories c ON c.id = p.category_id ORDER BY c.sort_order, p.name"""
        ).fetchall()
        ingredients = db.execute("SELECT * FROM ingredients ORDER BY name").fetchall()
        product_ingredient_links = {}
        for row in db.execute("SELECT product_id, ingredient_id FROM product_ingredients"):
            product_ingredient_links.setdefault(row["product_id"], []).append(row["ingredient_id"])
        menu_data = {}
        for product in products:
            if product["is_menu"]:
                menu_data[product["id"]] = []
                components = db.execute(
                    """SELECT mc.*, c.name AS category_name FROM menu_components mc
                       JOIN categories c ON c.id = mc.category_id
                       WHERE mc.menu_product_id = ? ORDER BY mc.id""",
                    (product["id"],),
                ).fetchall()
                for component in components:
                    options = db.execute(
                        """SELECT p.id, p.name, ms.surcharge_cents FROM menu_surcharges ms
                           JOIN products p ON p.id = ms.product_id
                           WHERE ms.menu_component_id = ? ORDER BY p.name""",
                        (component["id"],),
                    ).fetchall()
                    menu_data[product["id"]].append((component, options))
        return render_template(
            "admin/catalog.html", categories=categories, products=products,
            ingredients=ingredients, menu_data=menu_data,
            product_ingredient_links=product_ingredient_links,
        )

    @app.post("/admin/categories")
    @admin_required
    def save_category():
        name = request.form.get("name", "").strip()
        if not name:
            abort(400, "Nom de catégorie requis.")
        category_id = request.form.get("id")
        if category_id:
            get_db().execute(
                "UPDATE categories SET name = ?, active = ? WHERE id = ?",
                (name, int(request.form.get("active") == "1"), category_id),
            )
        else:
            get_db().execute("INSERT INTO categories (name) VALUES (?)", (name,))
        get_db().commit()
        flash("Catégorie enregistrée.", "success")
        return redirect(url_for("admin_catalog"))

    @app.post("/admin/ingredients")
    @admin_required
    def save_ingredient():
        name = request.form.get("name", "").strip()
        ingredient_id = request.form.get("id")
        if not name:
            abort(400, "Nom d'ingrédient requis.")
        if ingredient_id:
            get_db().execute(
                "UPDATE ingredients SET name = ?, active = ? WHERE id = ?",
                (name, int(request.form.get("active") == "1"), ingredient_id),
            )
        else:
            get_db().execute("INSERT INTO ingredients (name) VALUES (?)", (name,))
        get_db().commit()
        flash("Ingrédient enregistré.", "success")
        return redirect(url_for("admin_catalog"))

    @app.post("/admin/products")
    @admin_required
    def save_product():
        db = get_db()
        name = request.form.get("name", "").strip()
        try:
            category_id = int(request.form.get("category_id", ""))
            price_cents = int(request.form.get("price_cents", ""))
        except ValueError:
            abort(400, "Catégorie ou prix invalide.")
        if not name or price_cents < 0:
            abort(400, "Nom requis et prix positif en centimes.")
        category = db.execute("SELECT id FROM categories WHERE id = ?", (category_id,)).fetchone()
        if category is None:
            abort(400, "Catégorie invalide.")
        photo = None
        upload = request.files.get("photo")
        if upload and upload.filename:
            extension = Path(upload.filename).suffix.lower()
            spec = ALLOWED_IMAGE_TYPES.get(extension)
            if spec is None:
                abort(400, "Format photo non accepté (JPG, PNG ou WEBP).")
            content = upload.stream.read(3 * 1024 * 1024 + 1)
            if len(content) > 3 * 1024 * 1024:
                abort(413)
            image_format, signatures = spec
            if not any(content.startswith(signature) for signature in signatures):
                abort(400, "Le contenu de la photo ne correspond pas à son format.")
            try:
                with Image.open(BytesIO(content)) as image:
                    if image.format != image_format or image.width * image.height > 20_000_000:
                        abort(400, "Format ou dimensions de photo invalides.")
                    image.verify()
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                abort(400, "Fichier photo invalide.")
            photo = f"{uuid.uuid4().hex}{extension}"
            Path(app.config["UPLOAD_FOLDER"], photo).write_bytes(content)
        product_id = request.form.get("id")
        active = int(request.form.get("active") == "1")
        is_menu = int(request.form.get("is_menu") == "1")
        if product_id:
            old = db.execute("SELECT photo FROM products WHERE id = ?", (product_id,)).fetchone()
            if old is None:
                abort(404)
            photo = photo or old["photo"]
            db.execute(
                """UPDATE products SET category_id = ?, name = ?, price_cents = ?, photo = ?,
                   active = ?, is_menu = ? WHERE id = ?""",
                (category_id, name, price_cents, photo, active, is_menu, product_id),
            )
            db.execute("DELETE FROM product_ingredients WHERE product_id = ?", (product_id,))
        else:
            cursor = db.execute(
                """INSERT INTO products
                   (category_id, name, price_cents, photo, active, is_menu)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (category_id, name, price_cents, photo, active, is_menu),
            )
            product_id = cursor.lastrowid
        ingredients = request.form.getlist("ingredient_ids")
        for ingredient_id in ingredients:
            db.execute(
                "INSERT INTO product_ingredients (product_id, ingredient_id) VALUES (?, ?)",
                (product_id, ingredient_id),
            )
        if is_menu:
            for slot in SLOTS:
                try:
                    slot_category = int(request.form.get(f"category_{slot}", ""))
                except ValueError:
                    abort(400, "Chaque menu doit définir les trois catégories de choix.")
                existing_component = db.execute(
                    "SELECT id FROM menu_components WHERE menu_product_id = ? AND slot = ?",
                    (product_id, slot),
                ).fetchone()
                if existing_component:
                    db.execute(
                        "UPDATE menu_components SET category_id = ? WHERE id = ?",
                        (slot_category, existing_component["id"]),
                    )
                    component_id = existing_component["id"]
                else:
                    component_id = db.execute(
                        "INSERT INTO menu_components (menu_product_id, slot, category_id) VALUES (?, ?, ?)",
                        (product_id, slot, slot_category),
                    ).lastrowid
                db.execute(
                    """INSERT OR IGNORE INTO menu_surcharges
                       (menu_component_id, product_id, surcharge_cents)
                       SELECT ?, id, 0 FROM products
                       WHERE category_id = ? AND active = 1 AND is_menu = 0""",
                    (component_id, slot_category),
                )
        db.commit()
        flash("Produit enregistré.", "success")
        return redirect(url_for("admin_catalog"))

    @app.post("/admin/products/<int:product_id>/sold-out")
    @admin_required
    def toggle_sold_out(product_id):
        db = get_db()
        cursor = db.execute(
            "UPDATE products SET sold_out = CASE sold_out WHEN 1 THEN 0 ELSE 1 END WHERE id = ?",
            (product_id,),
        )
        if cursor.rowcount != 1:
            abort(404)
        db.commit()
        return redirect(url_for("admin_catalog"))

    @app.post("/admin/menus/options")
    @admin_required
    def save_menu_option():
        try:
            menu_id = int(request.form.get("menu_id", ""))
            component_id = int(request.form.get("component_id", ""))
            option_id = int(request.form.get("product_id", ""))
            surcharge = int(request.form.get("surcharge_cents", "0"))
        except ValueError:
            abort(400, "Choix de menu invalide.")
        db = get_db()
        valid = db.execute(
            """SELECT 1 FROM menu_components mc JOIN products p ON p.category_id = mc.category_id
               WHERE mc.id = ? AND mc.menu_product_id = ? AND p.id = ?""",
            (component_id, menu_id, option_id),
        ).fetchone()
        if valid is None or surcharge < 0:
            abort(400, "Option de menu invalide.")
        db.execute(
            """INSERT INTO menu_surcharges (menu_component_id, product_id, surcharge_cents)
               VALUES (?, ?, ?) ON CONFLICT(menu_component_id, product_id)
               DO UPDATE SET surcharge_cents = excluded.surcharge_cents""",
            (component_id, option_id, surcharge),
        )
        db.commit()
        return redirect(url_for("admin_catalog"))

    def order_row(order_number):
        return get_db().execute(
            "SELECT * FROM orders WHERE order_number = ?", (order_number,)
        ).fetchone()

    def transition_order(order_number, expected, target, paid=False):
        db = get_db()
        values = [target]
        paid_sql = ""
        if paid:
            paid_sql = ", paid_at = datetime('now')"
        cursor = db.execute(
            f"""UPDATE orders SET status = ?, updated_at = datetime('now'){paid_sql}
                WHERE order_number = ? AND status = ?""",
            (*values, order_number, expected),
        )
        db.commit()
        if cursor.rowcount != 1:
            abort(409, "Cette transition de commande est impossible.")

    @app.get("/team/kitchen")
    @admin_required
    def kitchen():
        orders = get_db().execute(
            """SELECT * FROM orders WHERE status = 'preparing'
               ORDER BY created_at, order_number"""
        ).fetchall()
        items = {order["id"]: order_items_for(order["id"]) for order in orders}
        return render_template("team/kitchen.html", orders=orders, items=items)

    @app.post("/team/orders/<int:order_number>/ready")
    @admin_required
    def mark_ready(order_number):
        transition_order(order_number, "preparing", "ready")
        return redirect(url_for("kitchen"))

    @app.get("/team/counter")
    @admin_required
    def counter():
        orders = get_db().execute(
            """SELECT * FROM orders WHERE status IN ('awaiting_payment', 'ready')
               ORDER BY created_at, order_number"""
        ).fetchall()
        items = {order["id"]: order_items_for(order["id"]) for order in orders}
        return render_template("team/counter.html", orders=orders, items=items)

    @app.post("/team/orders/<int:order_number>/pay")
    @admin_required
    def counter_pay(order_number):
        order = order_row(order_number)
        if order is None or order["payment_method"] != "counter":
            abort(409, "Cette commande ne peut pas être encaissée ici.")
        transition_order(order_number, "awaiting_payment", "preparing", paid=True)
        return redirect(url_for("counter"))

    @app.post("/team/orders/<int:order_number>/complete")
    @admin_required
    def complete_order(order_number):
        transition_order(order_number, "ready", "completed")
        return redirect(url_for("counter"))

    @app.post("/team/orders/<int:order_number>/cancel")
    @admin_required
    def cancel_order(order_number):
        db = get_db()
        cursor = db.execute(
            """UPDATE orders SET status = 'cancelled', updated_at = datetime('now')
               WHERE order_number = ? AND status IN ('awaiting_payment', 'preparing', 'ready')""",
            (order_number,),
        )
        db.commit()
        if cursor.rowcount != 1:
            abort(409, "Cette commande ne peut pas être annulée.")
        return redirect(url_for("counter"))

    @app.get("/room")
    def room_screen():
        orders = get_db().execute(
            """SELECT order_number, status FROM orders
               WHERE status IN ('preparing', 'ready') ORDER BY created_at, order_number"""
        ).fetchall()
        return render_template("team/room.html", orders=orders)

    @app.get("/api/room")
    def room_api():
        orders = get_db().execute(
            """SELECT order_number, status FROM orders
               WHERE status IN ('preparing', 'ready') ORDER BY created_at, order_number"""
        ).fetchall()
        return jsonify([dict(row) for row in orders])

    @app.get("/admin/orders")
    @admin_required
    def admin_orders():
        start = request.args.get("start", "")
        end = request.args.get("end", "")
        status = request.args.get("status", "")
        query = "SELECT * FROM orders WHERE 1 = 1"
        params = []
        if start:
            query += " AND date(created_at) >= ?"
            params.append(start)
        if end:
            query += " AND date(created_at) <= ?"
            params.append(end)
        if status in ("awaiting_payment", "preparing", "ready", "completed", "cancelled"):
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        orders = get_db().execute(query, params).fetchall()
        return render_template("admin/orders.html", orders=orders, start=start, end=end, status=status)

    @app.errorhandler(413)
    def too_large(_error):
        return "Photo trop volumineuse (3 Mo maximum).", 413

    app.jinja_env.globals["slot_labels"] = SLOT_LABELS
    app.jinja_env.globals["slots"] = SLOTS
    return app


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(
            current_app.config["DATABASE"], detect_types=sqlite3.PARSE_DECLTYPES
        )
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def init_db():
    db = get_db()
    db.executescript((BASE_DIR / "schema.sql").read_text(encoding="utf-8"))
    db.executescript((BASE_DIR / "seed.sql").read_text(encoding="utf-8"))
    db.commit()


def get_ingredient_id(product_id, name):
    row = get_db().execute(
        """SELECT i.id FROM ingredients i JOIN product_ingredients pi
           ON pi.ingredient_id = i.id WHERE pi.product_id = ? AND i.name = ?""",
        (product_id, name),
    ).fetchone()
    if row is None:
        abort(400, "Ingrédient invalide.")
    return row["id"]


app = create_app()
