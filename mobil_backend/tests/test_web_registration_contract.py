import ast
import unittest
from pathlib import Path


AUTH_SOURCE = Path(__file__).resolve().parents[1] / "app" / "routers" / "auth.py"


class WebRegistrationContractTests(unittest.TestCase):
    def test_web_registration_creates_local_session_without_requiring_woo(self):
        source = AUTH_SOURCE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

        register_source = ast.get_source_segment(source, functions["register"]) or ""

        self.assertIn("_upsert_local_account", register_source)
        self.assertIn("_create_session", register_source)
        self.assertIn("register_woo_sync_skipped", register_source)
        self.assertNotIn("session = await login", register_source)
        self.assertIn("Bu e-posta zaten kayıtlı", register_source)

    def test_password_reset_email_targets_existing_api_page(self):
        source = AUTH_SOURCE.read_text(encoding="utf-8")
        self.assertIn('PASSWORD_RESET_URL', source)
        self.assertIn('"https://api2.dansmagazin.net/auth/password-reset"', source)
        self.assertNotIn('/sifre-sifirla?token=', source)


if __name__ == "__main__":
    unittest.main()
