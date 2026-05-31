import imaplib
import smtplib
import email
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import decode_header
import os
from dotenv import load_dotenv
import anthropic

load_dotenv()

GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")
HYPERSPACE_API_KEY = os.getenv("HYPERSPACE_API_KEY")
HYPERSPACE_BASE_URL = os.getenv("HYPERSPACE_BASE_URL", "http://localhost:6655")

client = anthropic.Anthropic(
    api_key=HYPERSPACE_API_KEY,
    base_url=HYPERSPACE_BASE_URL,
)


def fetch_emails(max_emails=5):
    """Fetch the most recent unread emails from Gmail."""
    mail = imaplib.IMAP4_SSL("imap.gmail.com")
    mail.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
    mail.select("inbox")

    _, message_ids = mail.search(None, "UNSEEN")
    ids = message_ids[0].split()
    recent_ids = ids[-max_emails:] if len(ids) > max_emails else ids

    emails = []
    for msg_id in reversed(recent_ids):
        _, msg_data = mail.fetch(msg_id, "(RFC822)")
        msg = email.message_from_bytes(msg_data[0][1])

        subject, encoding = decode_header(msg["Subject"])[0]
        if isinstance(subject, bytes):
            subject = subject.decode(encoding or "utf-8")

        sender = msg.get("From", "")
        body = ""

        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
                    body = part.get_payload(decode=True).decode("utf-8", errors="ignore")
                    break
        else:
            body = msg.get_payload(decode=True).decode("utf-8", errors="ignore")

        emails.append({"id": msg_id, "subject": subject, "from": sender, "body": body})

    mail.logout()
    return emails


def summarize_emails(emails):
    """Use Claude to summarize a list of emails."""
    if not emails:
        print("No unread emails found.")
        return

    email_text = ""
    for i, e in enumerate(emails, 1):
        email_text += f"\n--- Email {i} ---\nFrom: {e['from']}\nSubject: {e['subject']}\n\n{e['body'][:1000]}\n"

    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=1024,
        thinking={"type": "adaptive"},
        messages=[
            {
                "role": "user",
                "content": f"Please summarize these emails briefly. For each one, note who it's from, the topic, and any action needed.\n\n{email_text}",
            }
        ],
    )

    print("\n=== Email Summary ===")
    for block in response.content:
        if block.type == "text":
            print(block.text)


def draft_reply(email_data):
    """Use Claude to draft a reply to an email."""
    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=1024,
        thinking={"type": "adaptive"},
        messages=[
            {
                "role": "user",
                "content": (
                    f"Draft a professional reply to this email.\n\n"
                    f"From: {email_data['from']}\n"
                    f"Subject: {email_data['subject']}\n\n"
                    f"{email_data['body'][:2000]}"
                ),
            }
        ],
    )

    draft = ""
    for block in response.content:
        if block.type == "text":
            draft = block.text
            break

    print(f"\n=== Draft Reply for '{email_data['subject']}' ===")
    print(draft)
    return draft


def send_email(to_address, subject, body):
    """Send an email via Gmail SMTP."""
    msg = MIMEMultipart()
    msg["From"] = GMAIL_ADDRESS
    msg["To"] = to_address
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
        server.sendmail(GMAIL_ADDRESS, to_address, msg.as_string())

    print(f"Email sent to {to_address}")


def run():
    print("Gmail AI Agent")
    print("==============")
    print("1. Summarize unread emails")
    print("2. Draft a reply to latest email")
    print("3. Exit")

    choice = input("\nChoose an option (1-3): ").strip()

    if choice == "1":
        print("\nFetching unread emails...")
        emails = fetch_emails(max_emails=5)
        summarize_emails(emails)

    elif choice == "2":
        print("\nFetching latest unread email...")
        emails = fetch_emails(max_emails=1)
        if emails:
            draft = draft_reply(emails[0])
            send_choice = input("\nSend this reply? (yes/no): ").strip().lower()
            if send_choice == "yes":
                sender_email = emails[0]["from"].split("<")[-1].rstrip(">")
                subject = "Re: " + emails[0]["subject"]
                send_email(sender_email, subject, draft)
        else:
            print("No unread emails to reply to.")

    elif choice == "3":
        print("Goodbye!")

    else:
        print("Invalid choice.")


if __name__ == "__main__":
    run()
