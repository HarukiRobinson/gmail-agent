import imaplib
import email
import smtplib
import os
import json
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import decode_header
from dotenv import load_dotenv
from openai import OpenAI
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

load_dotenv()

GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")
HYPERSPACE_API_KEY = os.getenv("HYPERSPACE_API_KEY")
HYPERSPACE_BASE_URL = os.getenv("HYPERSPACE_BASE_URL", "http://localhost:6655")

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
MODEL = "gpt-4.1"

client = OpenAI(
    api_key=HYPERSPACE_API_KEY,
    base_url=f"{HYPERSPACE_BASE_URL}/openai/v1",
)


def get_gmail_service():
    creds = None
    if os.path.exists("token.json"):
        creds = Credentials.from_authorized_user_file("token.json", SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file("credentials.json", SCOPES)
            creds = flow.run_local_server(port=0)
        with open("token.json", "w") as token:
            token.write(creds.to_json())
    return build("gmail", "v1", credentials=creds)


def get_or_create_label(service, label_name):
    existing = service.users().labels().list(userId="me").execute()
    for label in existing.get("labels", []):
        if label["name"].lower() == label_name.lower():
            return label["id"]
    new_label = service.users().labels().create(
        userId="me",
        body={"name": label_name, "labelListVisibility": "labelShow", "messageListVisibility": "show"},
    ).execute()
    return new_label["id"]


def apply_label(service, message_id, label_name):
    label_id = get_or_create_label(service, label_name)
    service.users().messages().modify(
        userId="me",
        id=message_id,
        body={"addLabelIds": [label_id]},
    ).execute()


def fetch_emails_imap(max_emails=10):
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

        emails.append({
            "imap_id": msg_id,
            "subject": subject,
            "from": sender,
            "body": body[:1500],
        })

    mail.logout()
    return emails


def fetch_gmail_api_ids(service, max_emails=10):
    result = service.users().messages().list(
        userId="me", labelIds=["INBOX", "UNREAD"], maxResults=max_emails
    ).execute()
    return [m["id"] for m in result.get("messages", [])]


def get_email_snippet(service, message_id):
    msg = service.users().messages().get(userId="me", id=message_id, format="metadata",
                                          metadataHeaders=["Subject", "From"]).execute()
    headers = {h["name"]: h["value"] for h in msg["payload"]["headers"]}
    return {
        "gmail_id": message_id,
        "subject": headers.get("Subject", "(no subject)"),
        "from": headers.get("From", ""),
        "snippet": msg.get("snippet", ""),
    }


def ai_call(prompt):
    response = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=1024,
    )
    return response.choices[0].message.content.strip()


def categorize_and_label_emails(service, emails):
    if not emails:
        print("No unread emails to categorize.")
        return

    email_list = ""
    for i, e in enumerate(emails, 1):
        email_list += f"\nEmail {i}:\nFrom: {e['from']}\nSubject: {e['subject']}\nPreview: {e['snippet']}\n"

    prompt = (
        "Look at these emails and assign each one a short category label "
        "(2-3 words max, e.g. 'Job Hunting', 'LinkedIn', 'Newsletters', 'Ads', 'Personal', 'Finance', etc.). "
        "Think about what topics actually appear and use natural category names. "
        "Respond ONLY with valid JSON in this format, nothing else:\n"
        '{"labels": [{"email_index": 1, "label": "Category Name"}, ...]}\n\n'
        f"{email_list}"
    )

    raw = ai_call(prompt)

    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()

    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        print("Unexpected response format:")
        print(raw)
        return

    print("\n=== Applying Labels ===")
    for item in result.get("labels", []):
        idx = item["email_index"] - 1
        label = item["label"]
        if 0 <= idx < len(emails):
            e = emails[idx]
            apply_label(service, e["gmail_id"], label)
            print(f"  [{label}] {e['subject'][:60]}")

    print("\nDone! Check your Gmail — labels are applied.")


def summarize_emails(emails):
    if not emails:
        print("No unread emails found.")
        return

    email_text = ""
    for i, e in enumerate(emails, 1):
        email_text += f"\n--- Email {i} ---\nFrom: {e['from']}\nSubject: {e['subject']}\n\n{e.get('body', e.get('snippet', ''))[:1000]}\n"

    result = ai_call(f"Summarize these emails. For each one: who it's from, the topic, and any action needed.\n\n{email_text}")
    print("\n=== Email Summary ===")
    print(result)


def draft_reply(email_data):
    prompt = (
        f"Draft a professional reply to this email.\n\n"
        f"From: {email_data['from']}\n"
        f"Subject: {email_data['subject']}\n\n"
        f"{email_data.get('body', email_data.get('snippet', ''))[:2000]}"
    )
    draft = ai_call(prompt)
    print(f"\n=== Draft Reply for '{email_data['subject']}' ===")
    print(draft)
    return draft


def send_email(to_address, subject, body):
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
    print("3. Label unread emails by topic (AI decides categories)")
    print("4. Exit")

    choice = input("\nChoose an option (1-4): ").strip()

    if choice == "1":
        print("\nFetching unread emails...")
        emails = fetch_emails_imap(max_emails=5)
        summarize_emails(emails)

    elif choice == "2":
        print("\nFetching latest unread email...")
        emails = fetch_emails_imap(max_emails=1)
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
        print("\nConnecting to Gmail API...")
        service = get_gmail_service()
        print("Fetching unread emails...")
        ids = fetch_gmail_api_ids(service, max_emails=10)
        if not ids:
            print("No unread emails found.")
            return
        emails = [get_email_snippet(service, mid) for mid in ids]
        print(f"Found {len(emails)} unread emails. Asking AI to categorize...")
        categorize_and_label_emails(service, emails)

    elif choice == "4":
        print("Goodbye!")

    else:
        print("Invalid choice.")


if __name__ == "__main__":
    run()
