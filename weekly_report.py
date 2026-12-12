from datetime import datetime, timedelta, timezone
import csv
import io
import os

from db import get_conn, init_db
from emailer import send_email

init_db()


def run():
    now = datetime.now(timezone.utc)
    week_ago = now - timedelta(days=7)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT created_at, name, email, subject, message, ip
                FROM contact_messages
                WHERE created_at >= %s
                ORDER BY created_at DESC
                """,
                (week_ago,)
            )
            rows = cur.fetchall()

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["created_at", "name", "email",
                    "subject", "message", "ip"])
    for r in rows:
        writer.writerow(r)

    csv_bytes = buffer.getvalue().encode("utf-8")

    send_email(
        to=os.environ["CONTACT_REPORT_EMAIL"],
        subject=f"Weekly Contact Messages ({len(rows)})",
        body=f"Report from {week_ago.date()} to {now.date()}",
        attachment_bytes=csv_bytes,
        attachment_name="contact_messages.csv"
    )

    print("Weekly email sent.")


if __name__ == "__main__":
    run()
