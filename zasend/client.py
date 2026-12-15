import base64
import hashlib
import hmac
import os
from urllib.parse import quote

import requests


DEFAULT_BASE_URL = "https://zasend.com/api/v1"


class ZaSendError(ValueError):
    """Base exception for zaSend client errors."""


class APIError(ZaSendError):
    """Raised when the zaSend API returns an error response."""

    def __init__(self, message, status_code=None, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        #: Set on a 403 when the API key lacks a permission, e.g. ``"inbound"``.
        self.missing_permission = body.get("missing_permission") if isinstance(body, dict) else None


class RateLimitError(APIError):
    """Raised when the API returns 429."""


class ValidationError(APIError):
    """Raised when the API returns a validation-style error."""


class ZaSend:
    """Lightweight client for the zaSend API."""

    def __init__(self, api_key, base_url=None, timeout=10, session=None):
        if not api_key:
            raise ZaSendError("API key is required")
        self.api_key = api_key
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._session = session or requests.Session()

    def send_email(self, idempotency_key=None, **message):
        """Send an email. ``attachments`` is a list built with :func:`attachment_from_file` (or
        ``{"filename": ..., "content": <base64>}`` dicts). With ``idempotency_key`` a retry of the same
        request within 24 hours returns the first result instead of sending again."""
        if "from_email" in message and "from" not in message:
            message["from"] = message.pop("from_email")
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._request("POST", "/emails/send", json=message, headers=headers)

    def send_batch(self, emails, idempotency_key=None):
        """Up to 100 different emails in one call; each item has the fields of :meth:`send_email`.

        A partial failure is not an exception: check ``failed`` and each item's ``status`` in ``results``.
        """
        items = []
        for item in emails:
            item = dict(item)
            if "from_email" in item and "from" not in item:
                item["from"] = item.pop("from_email")
            items.append({k: v for k, v in item.items() if v is not None})
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._request("POST", "/emails/batch", json={"emails": items}, headers=headers)

    def send_template_email(
        self,
        from_email,
        to,
        template,
        variables=None,
        cc=None,
        bcc=None,
        list_unsubscribe=None,
        list_unsubscribe_post=None,
    ):
        return self.send_email(
            **{
                "from": from_email,
                "to": to,
                "template": template,
                "variables": variables or {},
                "cc": cc,
                "bcc": bcc,
                "list_unsubscribe": list_unsubscribe,
                "list_unsubscribe_post": list_unsubscribe_post,
            }
        )

    def get_email(self, message_id):
        return self._request("GET", "/emails/{0}".format(message_id))

    def get_rate_limits(self):
        return self._request("GET", "/rate-limits")

    def list_domains(self):
        return self._request("GET", "/domains")

    def add_domain(self, domain):
        return self._request("POST", "/domains", json={"domain": domain})

    def verify_domain(self, domain_id):
        return self._request("POST", "/domains/{0}/verify".format(domain_id))

    def delete_domain(self, domain_id):
        return self._request("DELETE", "/domains/{0}".format(domain_id))

    def list_suppressions(self, page=None, per_page=None, reason=None):
        return self._request(
            "GET",
            "/suppressions",
            params={"page": page, "per_page": per_page, "reason": reason},
        )

    def add_suppression(self, email, reason="manual", details=None):
        return self._request(
            "POST",
            "/suppressions",
            json={"email": email, "reason": reason, "details": details},
        )

    def delete_suppression(self, suppression_id):
        return self._request("DELETE", "/suppressions/{0}".format(suppression_id))

    def list_webhooks(self):
        return self._request("GET", "/webhooks")

    def create_webhook(self, url, events, domain=None):
        """domain: send only this domain's events (default: all domains)."""
        body = {"url": url, "events": events}
        if domain:
            body["domain"] = domain
        return self._request("POST", "/webhooks", json=body)

    def delete_webhook(self, webhook_id):
        return self._request("DELETE", "/webhooks/{0}".format(webhook_id))

    def list_templates(self):
        return self._request("GET", "/templates")

    def create_template(self, **template):
        return self._request("POST", "/templates", json=template)

    def get_template(self, template_id):
        return self._request("GET", "/templates/{0}".format(template_id))

    def update_template(self, template_id, **template):
        return self._request("PUT", "/templates/{0}".format(template_id), json=template)

    def delete_template(self, template_id):
        return self._request("DELETE", "/templates/{0}".format(template_id))

    def list_inbound_messages(self, limit=None, domain=None, to=None, unread=None):
        """Received messages, newest first, without bodies."""
        return self._request("GET", "/inbound", params={
            "limit": limit, "domain": domain, "to": to, "unread": "1" if unread else None})

    def list_smtp_passwords(self, domain=None):
        """SMTP passwords for SMTP apps (never the passwords themselves)."""
        return self._request("GET", "/smtp-passwords", params={"domain": domain})

    def create_smtp_password(self, domain, name=None):
        """A new SMTP password; it is in ``password`` and returned only once. Works over SMTP only."""
        return self._request("POST", "/smtp-passwords", json={"domain": domain, "name": name})

    def delete_smtp_password(self, password_id):
        return self._request("DELETE", "/smtp-passwords/{0}".format(quote(str(password_id), safe="")))

    def list_api_keys(self):
        """Needs a Full access key."""
        return self._request("GET", "/api-keys")

    def create_api_key(self, name, access=None, domain=None, address=None):
        """``access``: "sending", "agent", "full" (default) or a list of permissions; ``domain`` limits
        the key to one verified domain, ``address`` to one address on it (for an AI agent). The new key
        is in ``key`` and returned only once."""
        return self._request("POST", "/api-keys",
                             json={"name": name, "access": access, "domain": domain, "address": address})

    def create_upload(self, file, filename=None):
        """Upload a file once and attach it to any number of emails for 24 hours as
        ``{"upload_id": ...}``. ``file`` is a path or an open binary file. Returns ``upload_id``,
        ``filename``, ``content_type``, ``size`` and ``expires_at``."""
        if isinstance(file, (str, os.PathLike)):
            with open(file, "rb") as handle:
                return self.create_upload(handle, filename or os.path.basename(file))
        name = filename or os.path.basename(getattr(file, "name", "") or "attachment")
        return self._request("POST", "/uploads", files={"file": (name, file)})

    def create_upload_link(self):
        """A one-time link that accepts one file for 15 minutes without the API key, for a tool
        that should not hold the key. Returns ``upload_id``, ``upload_url`` and a curl example."""
        return self._request("POST", "/upload-links")

    def revoke_api_key(self, key_id):
        return self._request("DELETE", "/api-keys/{0}".format(quote(str(key_id), safe="")))

    def mark_inbound_read(self, message_id):
        return self._request("POST", "/inbound/{0}/read".format(message_id))

    def mark_inbound_unread(self, message_id):
        return self._request("POST", "/inbound/{0}/unread".format(message_id))

    def reply_to_inbound_message(self, message_id, text=None, html=None, from_=None, cc=None, bcc=None,
                                 subject=None, mark_read=None, idempotency_key=None):
        """Reply in the same conversation; recipient and "Re:" subject are filled in.

        Sent from the address the message was sent to unless ``from_`` is given. The received
        message is marked read after replying unless ``mark_read=False``.
        """
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._request("POST", "/inbound/{0}/reply".format(message_id), json={
            "text": text, "html": html, "from": from_, "cc": cc, "bcc": bcc, "subject": subject,
            "mark_read": mark_read}, headers=headers)

    def get_inbound_message(self, message_id, mark_read=False):
        """A received message with its attachment list (no file content)."""
        return self._request("GET", "/inbound/{0}".format(message_id), params={"mark_read": "1" if mark_read else None})

    def download_inbound_attachment(self, message_id, index):
        """The bytes of one attachment of a received message (``index`` is the attachment id)."""
        return self._request("GET", "/inbound/{0}/attachments/{1}".format(message_id, int(index)), binary=True)

    def download_inbound_raw(self, message_id):
        """The original received message (.eml) as bytes."""
        return self._request("GET", "/inbound/{0}/raw".format(message_id), binary=True)

    def _request(self, method, path, json=None, params=None, headers=None, binary=False, files=None):
        headers = dict(headers or {}, **{
            "Authorization": "Bearer {0}".format(self.api_key),
            "Accept": "*/*" if binary else "application/json",
        })
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        extra = {"files": files} if files is not None else {}  # multipart upload; requests sets the boundary
        response = self._session.request(
            method,
            "{0}{1}".format(self.base_url, path),
            headers=headers,
            json={k: v for k, v in (json or {}).items() if v is not None} if json is not None else None,
            params=clean_params or None,
            timeout=self.timeout,
            **extra
        )

        if response.status_code == 204:
            return None
        if binary and response.ok:
            return response.content

        try:
            data = response.json()
        except ValueError as exc:
            if response.ok:
                raise APIError("API returned invalid JSON", response.status_code) from exc
            data = None

        if not response.ok:
            message = data.get("message") if isinstance(data, dict) else response.reason
            if response.status_code == 429:
                raise RateLimitError(message, response.status_code, data)
            if response.status_code in (400, 413, 415, 422):
                raise ValidationError(message, response.status_code, data)
            raise APIError("API error {0}: {1}".format(response.status_code, message), response.status_code, data)

        return data


def attachment_from_file(path, filename=None):
    """Read a file into the attachment format the API expects (base64 content)."""
    with open(path, "rb") as handle:
        content = base64.b64encode(handle.read()).decode("ascii")
    return {"filename": filename or os.path.basename(path), "content": content}


def verify_webhook_signature_v2(payload_body, secret, signature_header, tolerance=300, now=None):
    """Check X-zaSend-Signature-V2 ("t=<unix>,v1=<hmac of '<t>.<body>'>") and reject old deliveries."""
    import time

    parts = dict(item.strip().split("=", 1) for item in (signature_header or "").split(",") if "=" in item)
    timestamp, received = parts.get("t", ""), parts.get("v1", "")
    if not timestamp.isdigit() or not received:
        return False
    if abs((now if now is not None else time.time()) - int(timestamp)) > tolerance:
        return False
    if isinstance(payload_body, bytes):
        payload_body = payload_body.decode()
    expected = hmac.new(secret.encode(), "{0}.{1}".format(timestamp, payload_body).encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)


def verify_webhook_signature(payload_body, secret, signature_header):
    received = (signature_header or "").replace("sha256=", "", 1)
    if isinstance(payload_body, str):
        payload_body = payload_body.encode()
    expected = hmac.new(secret.encode(), payload_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)
