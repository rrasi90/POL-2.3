"""Provider-neutral external notification adapters.

POL does not hard-code a provider before the operational/provider procurement
choice is made. Concrete adapters implement the same deterministic contract.
No adapter performs a call without explicit endpoint/credential configuration.
"""

from __future__ import annotations

import hashlib
import os
import smtplib
import uuid
from dataclasses import dataclass
from email.message import EmailMessage

import requests


class ProviderConfigurationError(RuntimeError):
    pass


class ProviderTransientError(RuntimeError):
    pass


class ProviderPermanentError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderResult:
    provider: str
    provider_message_id: str | None
    provider_code: str | None
    metadata: dict


class BaseHttpProviderAdapter:
    channel = ""

    def __init__(self, provider_name: str, endpoint_env: str, token_env: str | None = None, timeout_seconds: float = 10.0):
        self.provider_name = provider_name
        self.endpoint = os.getenv(endpoint_env)
        self.token = os.getenv(token_env) if token_env else None
        self.timeout_seconds = timeout_seconds
        if not self.endpoint:
            raise ProviderConfigurationError(f"{provider_name}: missing endpoint configuration")

    def _headers(self, idempotency_key: str):
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _post(self, payload: dict, idempotency_key: str) -> ProviderResult:
        request_fingerprint = hashlib.sha256(
            (self.provider_name + "|" + self.channel + "|" + repr(sorted(payload.items()))).encode("utf-8")
        ).hexdigest()
        try:
            response = requests.post(
                self.endpoint,
                json=payload,
                headers=self._headers(idempotency_key),
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise ProviderTransientError(str(exc)) from exc

        provider_message_id = response.headers.get("X-Message-Id")
        provider_code = str(response.status_code)
        if 200 <= response.status_code < 300:
            body: dict = {}
            body_was_invalid = False
            try:
                parsed = response.json()
            except ValueError:
                parsed = None
                body_was_invalid = True
            if isinstance(parsed, dict):
                body = parsed
            elif parsed is not None:
                body_was_invalid = True
            provider_message_id = provider_message_id or body.get("message_id") or body.get("id")
            if not provider_message_id:
                detail = "an invalid body" if body_was_invalid else "no message id"
                raise ProviderTransientError(
                    f"{self.provider_name} returned HTTP {response.status_code} with {detail}"
                )
            return ProviderResult(
                provider=self.provider_name,
                provider_message_id=str(provider_message_id) if provider_message_id else None,
                provider_code=provider_code,
                metadata={"request_fingerprint": request_fingerprint, "response": body},
            )
        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderTransientError(f"{self.provider_name} returned HTTP {response.status_code}")
        raise ProviderPermanentError(f"{self.provider_name} returned HTTP {response.status_code}")


class GenericSmsProviderAdapter(BaseHttpProviderAdapter):
    channel = "SMS"

    def send(self, *, phone_number: str, title: str, body: str, idempotency_key: str):
        return self._post(
            {"to": phone_number, "title": title, "body": body, "request_id": idempotency_key},
            idempotency_key,
        )


class GenericPushProviderAdapter(BaseHttpProviderAdapter):
    channel = "PUSH"

    def send(self, *, push_token: str, title: str, body: str, data: dict, idempotency_key: str):
        return self._post(
            {"token": push_token, "title": title, "body": body, "data": data, "request_id": idempotency_key},
            idempotency_key,
        )


def _format_otp_email_text(phone_number: str, body: str, idempotency_key: str) -> str:
    return (
        f"POL Staging OTP Delivery\n"
        f"Target mobile: {phone_number}\n\n"
        f"{body}\n\n"
        f"Request ID: {idempotency_key}\n"
    )


class EmailResendOtpAdapter:
    """Send staging SMS-channel OTP payloads to an inbox via Resend HTTP API."""

    channel = "SMS"
    provider_name = "EMAIL_RESEND"

    def __init__(self, timeout_seconds: float = 10.0):
        self.api_key = os.getenv("POL_RESEND_API_KEY", "").strip()
        self.to_email = os.getenv("POL_OTP_EMAIL_TO", "").strip()
        self.from_email = os.getenv("POL_OTP_EMAIL_FROM", "POL Staging <onboarding@resend.dev>").strip()
        self.endpoint = os.getenv("POL_RESEND_ENDPOINT", "https://api.resend.com/emails").strip()
        self.timeout_seconds = timeout_seconds
        if not self.api_key:
            raise ProviderConfigurationError("EMAIL_RESEND: missing POL_RESEND_API_KEY configuration")
        if not self.to_email:
            raise ProviderConfigurationError("EMAIL_RESEND: missing POL_OTP_EMAIL_TO configuration")

    def send(self, *, phone_number: str, title: str, body: str, idempotency_key: str) -> ProviderResult:
        payload = {
            "from": self.from_email,
            "to": [self.to_email],
            "subject": f"[POL Staging] {title} ({phone_number})",
            "text": _format_otp_email_text(phone_number, body, idempotency_key),
        }
        request_fingerprint = hashlib.sha256(
            f"{self.provider_name}|{self.channel}|{phone_number}|{idempotency_key}".encode("utf-8")
        ).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "Idempotency-Key": idempotency_key,
        }
        try:
            response = requests.post(
                self.endpoint,
                json=payload,
                headers=headers,
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise ProviderTransientError(str(exc)) from exc

        if 200 <= response.status_code < 300:
            try:
                parsed = response.json()
            except ValueError as exc:
                raise ProviderTransientError(
                    f"{self.provider_name} returned HTTP {response.status_code} with invalid JSON"
                ) from exc
            msg_id = parsed.get("id") if isinstance(parsed, dict) else None
            if not msg_id:
                raise ProviderTransientError(
                    f"{self.provider_name} returned HTTP {response.status_code} with no message id"
                )
            return ProviderResult(
                provider=self.provider_name,
                provider_message_id=str(msg_id),
                provider_code=str(response.status_code),
                metadata={"request_fingerprint": request_fingerprint, "to": self.to_email},
            )
        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderTransientError(f"{self.provider_name} returned HTTP {response.status_code}")
        raise ProviderPermanentError(f"{self.provider_name} returned HTTP {response.status_code}: {response.text[:200]}")


class EmailSmtpOtpAdapter:
    """Send staging SMS-channel OTP payloads to an inbox over SMTP (e.g. Gmail)."""

    channel = "SMS"
    provider_name = "EMAIL_SMTP"

    def __init__(self, timeout_seconds: float = 10.0):
        self.host = os.getenv("POL_SMTP_HOST", "smtp.gmail.com").strip()
        self.port = int(os.getenv("POL_SMTP_PORT", "587").strip() or "587")
        self.user = os.getenv("POL_SMTP_USER", "").strip()
        self.password = os.getenv("POL_SMTP_PASSWORD", "").strip()
        self.to_email = os.getenv("POL_OTP_EMAIL_TO", "").strip() or self.user
        self.from_email = os.getenv("POL_OTP_EMAIL_FROM", "").strip() or self.user
        self.timeout_seconds = timeout_seconds
        if not self.user or not self.password:
            raise ProviderConfigurationError("EMAIL_SMTP: missing POL_SMTP_USER or POL_SMTP_PASSWORD")
        if not self.to_email:
            raise ProviderConfigurationError("EMAIL_SMTP: missing POL_OTP_EMAIL_TO configuration")

    def send(self, *, phone_number: str, title: str, body: str, idempotency_key: str) -> ProviderResult:
        msg = EmailMessage()
        msg["Subject"] = f"[POL Staging] {title} ({phone_number})"
        msg["From"] = self.from_email
        msg["To"] = self.to_email
        msg_id = f"<{idempotency_key}@pol-staging.local>"
        msg["Message-ID"] = msg_id
        msg.set_content(_format_otp_email_text(phone_number, body, idempotency_key))

        request_fingerprint = hashlib.sha256(
            f"{self.provider_name}|{self.channel}|{phone_number}|{idempotency_key}".encode("utf-8")
        ).hexdigest()
        try:
            if self.port == 465:
                with smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout_seconds) as smtp:
                    smtp.login(self.user, self.password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP(self.host, self.port, timeout=self.timeout_seconds) as smtp:
                    smtp.ehlo()
                    smtp.starttls()
                    smtp.ehlo()
                    smtp.login(self.user, self.password)
                    smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError as exc:
            raise ProviderPermanentError(f"EMAIL_SMTP authentication failed: {exc}") from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise ProviderTransientError(f"EMAIL_SMTP delivery error: {exc}") from exc

        return ProviderResult(
            provider=self.provider_name,
            provider_message_id=msg_id,
            provider_code="250",
            metadata={"request_fingerprint": request_fingerprint, "to": self.to_email},
        )


def build_adapter(channel: str):
    if channel == "SMS":
        provider = os.getenv("POL_SMS_PROVIDER", "GENERIC_SMS").strip().upper()
        if provider == "EMAIL_SMTP":
            return EmailSmtpOtpAdapter()
        if provider == "EMAIL_RESEND":
            return EmailResendOtpAdapter()
        return GenericSmsProviderAdapter(
            provider_name=provider or "GENERIC_SMS",
            endpoint_env="POL_SMS_ENDPOINT",
            token_env="POL_SMS_TOKEN",
        )
    if channel == "PUSH":
        return GenericPushProviderAdapter(
            provider_name=os.getenv("POL_PUSH_PROVIDER", "GENERIC_PUSH"),
            endpoint_env="POL_PUSH_ENDPOINT",
            token_env="POL_PUSH_TOKEN",
        )
    raise ProviderConfigurationError(f"Unsupported provider channel: {channel}")
