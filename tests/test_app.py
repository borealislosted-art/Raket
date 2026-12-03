import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app import create_app, init_db


class RaketTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        self.upload_path = Path(self.temp_dir.name) / "uploads"
        self.app = create_app({
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "DATABASE": str(self.db_path),
            "UPLOAD_FOLDER": str(self.upload_path),
            "SECRET_KEY": "test-key",
        })
        with self.app.app_context():
            init_db()
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def start_cart(self, product_id=1, **fields):
        self.client.post("/order/type", data={"order_type": "dine_in"})
        data = {"product_id": product_id, "quantity": 1, **fields}
        return self.client.post("/cart/add", data=data)

    def create_paid_order(self, payment_method="card"):
        self.start_cart()
        return self.client.post("/checkout", data={"payment_method": payment_method})

    def query(self, sql, params=()):
        db = sqlite3.connect(self.db_path)
        try:
            db.row_factory = sqlite3.Row
            return db.execute(sql, params).fetchall()
        finally:
            db.close()

    def test_order_total_is_server_calculated_in_cents(self):
        self.start_cart(product_id=1, quantity=2)
        response = self.client.post("/checkout", data={"payment_method": "card"})
        self.assertEqual(response.status_code, 302)
        order = self.query("SELECT total_cents, status FROM orders")[0]
        self.assertEqual(order["total_cents"], 1700)
        self.assertEqual(order["status"], "preparing")

    def test_menu_requires_valid_choices_and_computes_surcharge(self):
        self.client.post("/order/type", data={"order_type": "takeaway"})
        invalid = self.client.post("/cart/add", data={
            "product_id": 7, "quantity": 1,
            "choice_main": 3, "choice_side": 1, "choice_drink": 1,
        })
        self.assertEqual(invalid.status_code, 400)
        valid = self.client.post("/cart/add", data={
            "product_id": 7, "quantity": 1,
            "choice_main": 1, "choice_side": 3, "choice_drink": 6,
            "removed": "3",
        })
        self.assertEqual(valid.status_code, 302)
        self.client.post("/checkout", data={"payment_method": "card"})
        order = self.query("SELECT total_cents FROM orders")[0]
        self.assertEqual(order["total_cents"], 1340)
        item = self.query("SELECT choices_json FROM order_items")[0]
        self.assertIn("Limonade", item["choices_json"])
        self.assertIn("Salade", item["choices_json"])

    def test_repeated_submit_uses_idempotency_key(self):
        self.start_cart(product_id=1)
        original_session = self.client.get_cookie("session")
        first = self.client.post("/checkout", data={"payment_method": "card"})
        self.assertEqual(first.status_code, 302)
        self.client.set_cookie("session", original_session.value)
        second = self.client.post("/checkout", data={"payment_method": "card"})
        self.assertEqual(second.status_code, 302)
        self.assertEqual(len(self.query("SELECT id FROM orders")), 1)

    def test_invalid_status_transition_is_rejected(self):
        self.create_paid_order()
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
        response = self.client.post("/team/orders/1001/complete")
        self.assertEqual(response.status_code, 409)

    def test_paid_order_moves_through_kitchen_and_counter(self):
        self.create_paid_order()
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
        ready = self.client.post("/team/orders/1001/ready")
        self.assertEqual(ready.status_code, 302)
        completed = self.client.post("/team/orders/1001/complete")
        self.assertEqual(completed.status_code, 302)
        self.assertEqual(self.query("SELECT status FROM orders")[0]["status"], "completed")

    def test_counter_payment_starts_preparation_only_after_payment(self):
        response = self.create_paid_order(payment_method="counter")
        self.assertEqual(response.status_code, 302)
        order = self.query("SELECT status, paid_at FROM orders")[0]
        self.assertEqual(order["status"], "awaiting_payment")
        self.assertIsNone(order["paid_at"])
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
        response = self.client.post("/team/orders/1001/pay")
        self.assertEqual(response.status_code, 302)
        order = self.query("SELECT status, paid_at FROM orders")[0]
        self.assertEqual(order["status"], "preparing")
        self.assertIsNotNone(order["paid_at"])

    def test_team_screens_and_kiosk_menu_render(self):
        self.client.post("/order/type", data={"order_type": "dine_in"})
        self.assertEqual(self.client.get("/menu").status_code, 200)
        self.client.post("/cart/add", data={"product_id": 1, "quantity": 1})
        checkout = self.client.get("/checkout")
        self.assertEqual(checkout.status_code, 200)
        self.assertIn(b"idle-warning", checkout.data)
        self.create_paid_order()
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
        self.assertEqual(self.client.get("/team/kitchen").status_code, 200)
        self.assertEqual(self.client.get("/team/counter").status_code, 200)
        self.assertEqual(self.client.get("/admin/catalog").status_code, 200)
        self.assertEqual(self.client.get("/admin").status_code, 200)

    def test_admin_pages_require_authentication(self):
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.location)

    def test_photo_upload_is_validated_and_filename_is_generated(self):
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
        image_bytes = io.BytesIO()
        Image.new("RGB", (1, 1), color="teal").save(image_bytes, format="PNG")
        image_bytes.seek(0)
        response = self.client.post("/admin/products", data={
            "name": "Photo test", "category_id": "1", "price_cents": "250",
            "active": "1",
            "photo": (image_bytes, "preuve.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 302)
        product = self.query("SELECT photo FROM products WHERE name = ?", ("Photo test",))[0]
        self.assertNotEqual(product["photo"], "preuve.png")
        self.assertTrue((self.upload_path / product["photo"]).is_file())

        rejected = self.client.post("/admin/products", data={
            "name": "Faux type", "category_id": "1", "price_cents": "250",
            "photo": (io.BytesIO(b"not an image"), "fake.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(rejected.status_code, 400)
        oversized = self.client.post("/admin/products", data={
            "name": "Trop grande", "category_id": "1", "price_cents": "250",
            "photo": (io.BytesIO(b"x" * (3 * 1024 * 1024 + 1)), "large.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(oversized.status_code, 413)


if __name__ == "__main__":
    unittest.main()
