import os
import smtplib
from email.message import EmailMessage


def send_email(to, subject, body, attachment_bytes=None, attachment_name=None):
    host = os.environ["SMTP_HOST"]
    port = int(os.environ["SMTP_PORT"])
    user = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    from_email = os.environ["SMTP_FROM"]

    msg = EmailMessage()
    msg["From"] = from_email
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    if attachment_bytes:
        msg.add_attachment(
            attachment_bytes,
            maintype="text",
            subtype="csv",
            filename=attachment_name
        )

    with smtplib.SMTP(host, port) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)
