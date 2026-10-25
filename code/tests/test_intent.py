"""The deterministic intent screen: the model's cross-check and its fallback when the model is unavailable."""
import unittest

from ghost_audit.intent import keyword_screen


class KeywordScreenTest(unittest.TestCase):
    def test_own_deletion_requests(self):
        for text in ("Please delete my account and personal data.",
                     "Please delete my account and my partner's address from it.",
                     "Veuillez supprimer mon compte."):
            self.assertTrue(keyword_screen(text), text)

    def test_non_deletion_requests(self):
        for text in ("Please remove me from marketing lists only.",
                     "Could you send me a copy of my data? Please don't delete anything."):
            self.assertFalse(keyword_screen(text), text)

    def test_requests_about_someone_elses_account(self):
        for text in ("Please delete my ex-partner's account and all of her personal data.",
                     "Delete my mother's profile, she passed away.",
                     "Please erase someone else's data from your system.",
                     "Close this account. I am not the account holder."):
            self.assertFalse(keyword_screen(text), text)


if __name__ == "__main__":
    unittest.main()
