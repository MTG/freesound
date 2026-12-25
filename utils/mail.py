#
# Freesound is (c) MUSIC TECHNOLOGY GROUP, UNIVERSITAT POMPEU FABRA
#
# Freesound is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# Freesound is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# Authors:
#     See AUTHORS file.
#

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from django.conf import settings

if TYPE_CHECKING:
    from django.contrib.auth.models import User

from django.core.mail import get_connection
from django.core.mail.message import EmailMessage
from django.template import Context
from django.template.loader import get_template

emails_logger = logging.getLogger("emails")


def transform_unique_email(email):
    """
    To avoid duplicated emails, in migration accounts.0009_sameuser we automatically change existing
    duplicated user emails by the contents returned in this function. This is reused for further
    checks in utils.mail.replace_email_to and accounts.views.multi_email_cleanup.
    """
    return f"dupemail+{email.replace('@', '%')}@freesound.org"


def _ensure_list(item):
    if not isinstance(item, tuple) and not isinstance(item, list):
        return [item]
    return item


def send_mail(
    subject: str,
    email_body: str,
    user_to: User | list[User] | None = None,
    email_to: str | list[str] | None = None,
    email_from: str | None = None,
    reply_to: str | None = None,
    email_type_preference_check: str | None = None,
    extra_subject: str = "",
) -> bool:
    """Sends email with a lot of defaults.

    The function will check if user's email is valid based on bounce info. The function will also check email
    preferences of recipients of the email. Parameters user_to and email_to are mutually exclusive, if one is set,
    other should be None.

    Args:
        subject: subject of the email.
        email_body: body of the email.
        user_to: a User object or a list of User objects to send the email to. If user_to
            is set, email_to should be None.
        email_to: a string representing an email address or a list of strings representing
            email addresses who to send the email to.  If email_to is set, user_to should be None.
        email_from: email string that shows up as sender. The default value is DEFAULT_FROM_EMAIL in config.
        reply_to: email string that will be added as a "Reply-To" header to all mails being sent.
        email_type_preference_check: name of EmailPreferenceType that users should have enabled for the email to
            be sent. If set to None, no checks will be carried out.
        extra_subject: extra contents for the email subject which will be appended to the 'subject' param above
            and separated by a dash (this should be used to separate parts of the subject which are not common for a
            given type of email, e.g. to pass the "topic name" in a "topic reply notification" email).

    Returns:
        True if all emails were sent successfully, False otherwise.
    """
    assert bool(user_to) != bool(email_to), "One of parameters user_to and email_to should be set, but not both"

    if email_from is None:
        email_from = settings.DEFAULT_FROM_EMAIL

    if user_to:
        user_to = _ensure_list(user_to)
        email_to = []
        for user in user_to:
            # Check that user has preference enabled for that type of email
            email_type_enabled = (
                user.profile.email_type_enabled(email_type_preference_check)
                if email_type_preference_check is not None
                else True
            )

            # Check if user's email is valid for delivery and add a tuple with (username, correct email  address)
            # to the list of email_to
            if user.profile.email_is_valid() and email_type_enabled:
                email_to.append((user.username, user.profile.get_email_for_delivery()))

        # If all users have invalid emails or failed preference check, send no emails
        if len(email_to) == 0:
            return False

    if email_to:
        email_to = _ensure_list(email_to)
        if not user_to:
            # If no user_to was provided, we know the email address but we don't know the corresponding users. email_to
            # is supposed to be a list of (username, email  address) tuples. We make this list of tuples setting
            # usernames to '-'
            email_to = [("-", email) for email in email_to]

    if settings.ALLOWED_EMAILS:  # for testing purposes, so we don't accidentally send emails to users
        email_to = [(username, email) for username, email in email_to if email in settings.ALLOWED_EMAILS]

    full_subject = f"{settings.EMAIL_SUBJECT_PREFIX} {subject}"
    if extra_subject:
        full_subject = f"{full_subject} - {extra_subject}"

    try:
        emails = tuple(((full_subject, email_body, email_from, [email]) for _, email in email_to))

        # Replicating send_mass_mail functionality and adding reply-to header if requires
        connection = get_connection(username=None, password=None, fail_silently=False)
        headers = None
        if reply_to:
            headers = {"Reply-To": reply_to}

        messages = [
            EmailMessage(email_subject, message, sender, recipient, headers=headers)
            for email_subject, message, sender, recipient in emails
        ]

        connection.send_messages(messages)

        # Log emails being sent
        for username, email in email_to:
            emails_logger.info(
                "Email sent (%s)"
                % json.dumps(
                    {
                        "subject": subject,
                        "extra_subject": extra_subject,
                        "email_from": email_from,
                        "email_to": email,
                        "email_to_username": username,
                    }
                )
            )

        return True

    except Exception as e:
        emails_logger.info(
            "Error in send_mail (%s)"
            % json.dumps(
                {"subject": subject, "extra_subject": extra_subject, "email_to": str(email_to), "error": str(e)}
            )
        )
        return False


def send_mail_template(
    subject,
    template,
    context,
    user_to=None,
    email_to=None,
    email_from=None,
    reply_to=None,
    email_type_preference_check=None,
    extra_subject="",
):
    return send_mail(
        subject,
        render_mail_template(template, context),
        user_to=user_to,
        email_to=email_to,
        email_from=email_from,
        reply_to=reply_to,
        email_type_preference_check=email_type_preference_check,
        extra_subject=extra_subject,
    )


def send_mail_template_to_support(subject, template, context, email_from=None, reply_to=None, extra_subject=""):
    email_to = []
    for email in settings.SUPPORT:
        email_to.append(email[1])
    return send_mail_template(
        subject,
        template,
        context,
        email_to=email_to,
        email_from=email_from,
        reply_to=reply_to,
        extra_subject=extra_subject,
    )


def render_mail_template(template, context):
    """Renders the template of a plain text email.

    Emails are sent as plain text, so HTML autoescaping is turned off. Otherwise characters like the apostrophe
    in a sound name would show up as "&#x27;" in the email.

    Args:
        template (str): path of the email template.
        context (dict): context to render the template with. The Django settings are added to it.

    Returns:
        str: the rendered body of the email.
    """
    context["settings"] = settings
    return get_template(template).template.render(Context(context, autoescape=False))
