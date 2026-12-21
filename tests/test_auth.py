import hashlib
import unittest

from auth import hash_password, verify_password


class PasswordHashingTests(unittest.TestCase):
    def test_password_hash_is_salted(self):
        first = hash_password("correct horse battery staple")
        second = hash_password("correct horse battery staple")
        self.assertNotEqual(first, second)
        self.assertTrue(verify_password("correct horse battery staple", first)[0])
        self.assertFalse(verify_password("wrong password", first)[0])

    def test_legacy_sha256_hash_is_accepted_for_upgrade(self):
        legacy = hashlib.sha256("legacy-password".encode("utf-8")).hexdigest()
        self.assertEqual(verify_password("legacy-password", legacy), (True, True))
        self.assertEqual(verify_password("not-it", legacy), (False, True))

    def test_malformed_pbkdf2_hash_is_rejected(self):
        self.assertEqual(verify_password("anything", "pbkdf2_sha256$bad"), (False, False))


if __name__ == "__main__":
    unittest.main()
