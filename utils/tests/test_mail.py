from types import SimpleNamespace

from django.core import mail
from django.test import TestCase, override_settings

from utils.mail import render_mail_template, send_mail_template

SOUND_NAME = """Cat Saying "Meow" I'm A Cat <Meow> & Purr"""


@override_settings(ALLOWED_EMAILS=[])
class MailTemplateTest(TestCase):
    """Emails are plain text, so variables should not be HTML-escaped in them."""

    def setUp(self):
        self.sound = SimpleNamespace(id=1, original_filename=SOUND_NAME, user=SimpleNamespace(username="uploader"))

    def test_send_mail_template_does_not_escape_html(self):
        send_mail_template(
            "subject",
            "emails/email_new_comment.txt",
            {"sound": self.sound, "user": SimpleNamespace(username="commenter"), "comment": "It's <b>great</b>"},
            email_to="uploader@example.com",
        )

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].content_subtype, "plain")
        self.assertIn(f"comment about {SOUND_NAME}:", mail.outbox[0].body)
        # HTML tags are still removed from the comment
        self.assertIn("\nIt's great\n", mail.outbox[0].body)

    def test_render_mail_template_does_not_escape_html(self):
        body = render_mail_template(
            "emails/email_stream.txt",
            {
                "username": "follower",
                "users_sounds": [("uploader", [self.sound], ("", ""), 0, 1)],
                "tags_sounds": [(["rock'n'roll", "drum&bass"], [self.sound], ("", ""), 0, 1)],
            },
        )

        self.assertEqual(body.count(SOUND_NAME), 2)
        self.assertIn("[rock'n'roll, drum&bass]", body)
