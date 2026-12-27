from __future__ import annotations

import base64
import os
import smtplib
from dataclasses import dataclass
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import httpx

RESEND_API_URL = "https://api.resend.com/emails"


class EmailDeliveryError(RuntimeError):
    """Raised when email sending fails across all configured providers."""


@dataclass(frozen=True)
class InlineAttachment:
    filename: str
    content_id: str
    path: Path
    content_type: str = "image/gif"


def _parse_recipients(raw_to: str) -> list[str]:
    return [addr.strip() for addr in raw_to.split(",") if addr.strip()]


def send_via_resend(
    subject: str,
    html_body: str,
    text_body: str,
    recipients: list[str],
    api_key: str,
    sender: str,
    inline_attachments: list[InlineAttachment] | None = None,
    client: httpx.Client | None = None,
) -> dict:
    payload: dict = {
        "from": sender,
        "to": recipients,
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }
    if inline_attachments:
        encoded_attachments = []
        for att in inline_attachments:
            if not att.path.is_file():
                continue
            b64 = base64.b64encode(att.path.read_bytes()).decode("ascii")
            encoded_attachments.append(
                {
                    "filename": att.filename,
                    "content": b64,
                    "content_id": att.content_id,
                    "content_type": att.content_type,
                }
            )
        if encoded_attachments:
            payload["attachments"] = encoded_attachments

    owns_client = client is None
    http = client or httpx.Client(timeout=30.0)
    try:
        resp = http.post(
            RESEND_API_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()
    finally:
        if owns_client:
            http.close()


def send_via_smtp(
    subject: str,
    html_body: str,
    text_body: str,
    recipients: list[str],
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    sender: str,
    inline_attachments: list[InlineAttachment] | None = None,
) -> None:
    alt_part = MIMEMultipart("alternative")
    alt_part.attach(MIMEText(text_body, "plain", "utf-8"))
    alt_part.attach(MIMEText(html_body, "html", "utf-8"))

    valid_atts = [att for att in (inline_attachments or []) if att.path.is_file()]
    if valid_atts:
        msg: MIMEMultipart = MIMEMultipart("related")
        msg.attach(alt_part)
        for att in valid_atts:
            subtype = att.content_type.split("/")[-1] if "/" in att.content_type else "gif"
            img_part = MIMEImage(att.path.read_bytes(), _subtype=subtype)
            img_part.add_header("Content-ID", f"<{att.content_id}>")
            img_part.add_header("Content-Disposition", "inline", filename=att.filename)
            msg.attach(img_part)
    else:
        msg = alt_part

    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30) as server:
            server.login(smtp_user, smtp_password)
            server.sendmail(sender, recipients, msg.as_string())
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(smtp_user, smtp_password)
            server.sendmail(sender, recipients, msg.as_string())


def send_digest_email(
    subject: str,
    html_body: str,
    text_body: str,
    inline_attachments: list[InlineAttachment] | None = None,
    client: httpx.Client | None = None,
) -> str:
    """Send digest email using Resend primary and Gmail SMTP fallback.

    Returns the provider name used ('resend' or 'smtp').
    """
    provider = os.getenv("EMAIL_PROVIDER", "auto").strip().lower()
    recipients = _parse_recipients(os.getenv("EMAIL_TO", ""))
    if not recipients:
        raise EmailDeliveryError("未配置 EMAIL_TO 收件邮箱，无法发送邮件。")

    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    resend_from = os.getenv("EMAIL_FROM", "Football Digest <onboarding@resend.dev>").strip()

    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587").strip() or "587")
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "").strip()
    smtp_from = os.getenv("SMTP_FROM", "").strip() or smtp_user

    errors: list[str] = []

    if provider in ("auto", "resend"):
        if resend_key:
            try:
                send_via_resend(
                    subject=subject,
                    html_body=html_body,
                    text_body=text_body,
                    recipients=recipients,
                    api_key=resend_key,
                    sender=resend_from,
                    inline_attachments=inline_attachments,
                    client=client,
                )
                return "resend"
            except Exception as exc:
                errors.append(f"Resend 发送失败: {exc}")
                if provider == "resend":
                    raise EmailDeliveryError(errors[-1]) from exc
        elif provider == "resend":
            raise EmailDeliveryError("EMAIL_PROVIDER=resend 但未配置 RESEND_API_KEY。")

    if provider in ("auto", "smtp"):
        if smtp_user and smtp_password:
            try:
                send_via_smtp(
                    subject=subject,
                    html_body=html_body,
                    text_body=text_body,
                    recipients=recipients,
                    smtp_host=smtp_host,
                    smtp_port=smtp_port,
                    smtp_user=smtp_user,
                    smtp_password=smtp_password,
                    sender=smtp_from,
                    inline_attachments=inline_attachments,
                )
                return "smtp"
            except Exception as exc:
                errors.append(f"SMTP 发送失败: {exc}")
                raise EmailDeliveryError("；".join(errors)) from exc
        elif provider == "smtp":
            raise EmailDeliveryError("EMAIL_PROVIDER=smtp 但未配置 SMTP_USER 或 SMTP_PASSWORD。")

    detail = "；".join(errors) if errors else "RESEND_API_KEY 与 SMTP_USER/SMTP_PASSWORD 均未配置。"
    raise EmailDeliveryError(f"没有可用的邮件发送通道：{detail}")
