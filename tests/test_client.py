import hashlib
import hmac

import pytest

from zasend import APIError, RateLimitError, ValidationError, ZaSend, ZaSendError, attachment_from_file, verify_webhook_signature, verify_webhook_signature_v2


class Response:
    def __init__(self, body=None, status_code=200, ok=True, reason="OK"):
        self._body = body
        self.status_code = status_code
        self.ok = ok
        self.reason = reason

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


def test_send_email_posts_json_with_bearer_auth():
    session = Session(Response({"success": True, "message_id": "msg_123"}))
    client = ZaSend("key", base_url="https://example.test/api/v1", session=session)

    result = client.send_email(
        **{
            "from": "noreply@example.com",
            "to": "user@example.com",
            "subject": "Hello",
            "text": "Body",
        }
    )

    args, kwargs = session.calls[0]
    assert args == ("POST", "https://example.test/api/v1/emails/send")
    assert kwargs["headers"]["Authorization"] == "Bearer key"
    assert kwargs["json"]["subject"] == "Hello"
    assert result["message_id"] == "msg_123"


def test_list_suppressions_sends_query_parameters():
    session = Session(Response({"suppressions": []}))
    client = ZaSend("key", base_url="https://example.test/api/v1", session=session)

    client.list_suppressions(page=2, per_page=100, reason="bounce")

    _, kwargs = session.calls[0]
    assert kwargs["params"] == {"page": 2, "per_page": 100, "reason": "bounce"}


def test_typed_errors():
    with pytest.raises(RateLimitError):
        ZaSend("key", session=Session(Response({"message": "slow down"}, 429, False))).get_rate_limits()

    with pytest.raises(ValidationError):
        ZaSend("key", session=Session(Response({"message": "bad email"}, 422, False))).send_email()

    with pytest.raises(APIError):
        ZaSend("key", session=Session(Response({"message": "missing"}, 404, False))).get_email("missing")


def test_delete_methods_return_none_for_204():
    client = ZaSend("key", session=Session(Response(None, 204, True)))

    assert client.delete_webhook("hook_123") is None


def test_webhook_signature_verification_accepts_valid_signature():
    body = b'{"event":"accepted_by_postfix"}'
    secret = "secret"
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert verify_webhook_signature(body, secret, "sha256={0}".format(signature))


def test_client_errors_still_behave_like_value_error():
    assert issubclass(APIError, ZaSendError)
    assert issubclass(RateLimitError, APIError)
    assert issubclass(ValidationError, APIError)
    assert issubclass(ZaSendError, ValueError)


def test_attachment_from_file_and_idempotency_key(tmp_path):
    path = tmp_path / "invoice.pdf"
    path.write_bytes(b"%PDF-1.4 hello")
    attachment = attachment_from_file(str(path))
    assert attachment == {"filename": "invoice.pdf", "content": "JVBERi0xLjQgaGVsbG8="}
    assert attachment_from_file(str(path), filename="renamed.pdf")["filename"] == "renamed.pdf"

    session = Session(Response({"success": True, "message_id": "msg_1", "status": "queued"}))
    client = ZaSend("key", session=session)
    client.send_email(
        idempotency_key="order-1",
        from_email="noreply@example.com",
        to="user@example.com",
        subject="Invoice",
        text="See attached",
        attachments=[attachment],
    )
    _args, kwargs = session.calls[0]
    assert kwargs["headers"]["Idempotency-Key"] == "order-1"
    assert kwargs["json"]["attachments"][0]["filename"] == "invoice.pdf"


def test_attachment_errors_are_validation_errors():
    for status in (413, 415):
        client = ZaSend("key", session=Session(Response({"message": "nope"}, status_code=status, ok=False, reason="x")))
        with pytest.raises(ValidationError):
            client.send_email(from_email="a@example.com", to="b@example.com", subject="s", text="t")


class BinaryResponse(Response):
    def __init__(self, content, **kwargs):
        super().__init__(body=ValueError("not json"), **kwargs)
        self.content = content


def test_inbound_downloads_return_bytes_and_use_the_right_paths():
    session = Session(BinaryResponse(b"%PDF-1.4 hello"))
    client = ZaSend("key", base_url="https://example.test/api/v1", session=session)
    assert client.download_inbound_attachment("msg-1", 0) == b"%PDF-1.4 hello"
    assert client.download_inbound_raw("msg-1") == b"%PDF-1.4 hello"
    urls = [args[1] for args, _kwargs in session.calls]
    assert urls == [
        "https://example.test/api/v1/inbound/msg-1/attachments/0",
        "https://example.test/api/v1/inbound/msg-1/raw",
    ]
    assert session.calls[0][1]["headers"]["Accept"] == "*/*"


def test_get_inbound_message_and_download_errors():
    message = {"id": "msg-1", "attachments": [{"id": 0, "filename": "a.pdf"}]}
    assert ZaSend("key", session=Session(Response(message))).get_inbound_message("msg-1")["attachments"][0]["id"] == 0
    missing = ZaSend("key", session=Session(Response({"message": "Files for this message were not kept."},
                                                      status_code=404, ok=False, reason="Not Found")))
    with pytest.raises(APIError):
        missing.download_inbound_raw("msg-1")


def test_send_batch_posts_emails_list():
    session = Session(Response({"success": False, "queued": 1, "failed": 1, "results": []}, status_code=207))
    client = ZaSend("key", base_url="https://example.test/api/v1", session=session)
    result = client.send_batch([{"from_email": "a@example.com", "to": "b@example.com", "cc": None},
                                {"from": "a@example.com", "to": "c@example.com"}], idempotency_key="k1")
    args, kwargs = session.calls[0]
    assert args == ("POST", "https://example.test/api/v1/emails/batch")
    assert kwargs["json"]["emails"][0] == {"from": "a@example.com", "to": "b@example.com"}
    assert kwargs["headers"]["Idempotency-Key"] == "k1"
    assert result["failed"] == 1


def test_verify_webhook_signature_v2():
    body = '{"event":"failed"}'
    sig = hmac.new(b"s3cret", b"1700000000." + body.encode(), hashlib.sha256).hexdigest()
    header = "t=1700000000,v1=" + sig
    assert verify_webhook_signature_v2(body, "s3cret", header, now=1700000100)
    assert verify_webhook_signature_v2(body.encode(), "s3cret", header, now=1700000100)
    assert not verify_webhook_signature_v2(body, "s3cret", header, now=1700001000)
    assert not verify_webhook_signature_v2(body + " ", "s3cret", header, now=1700000100)
    assert not verify_webhook_signature_v2(body, "s3cret", "garbage", now=1700000100)


def test_smtp_password_api_key_and_inbox_methods():
    session = Session(Response({"ok": True}))
    client = ZaSend("key", base_url="https://example.test/api/v1", session=session)
    client.list_smtp_passwords(domain="acme.com")
    client.create_smtp_password("acme.com", name="WordPress")
    client.delete_smtp_password("pw/1")
    client.list_api_keys()
    client.create_api_key("Bot", access="agent", domain="acme.com")
    client.create_api_key("Plain")
    client.revoke_api_key("k1")
    client.list_inbound_messages(limit=5, unread=True)
    client.get_inbound_message("m1", mark_read=True)
    client.mark_inbound_read("m1")
    client.mark_inbound_unread("m1")
    client.reply_to_inbound_message("m1", text="Thanks", mark_read=False)
    inbox = [(args[0], args[1].replace("https://example.test/api/v1", ""), kwargs.get("json"), kwargs.get("params"))
             for args, kwargs in session.calls[-4:]]
    assert inbox[0][:2] == ("GET", "/inbound/m1") and inbox[0][3] == {"mark_read": "1"}
    assert [c[:2] for c in inbox[1:3]] == [("POST", "/inbound/m1/read"), ("POST", "/inbound/m1/unread")]
    assert inbox[3][1] == "/inbound/m1/reply"
    assert {k: v for k, v in inbox[3][2].items() if v is not None} == {"text": "Thanks", "mark_read": False}
    del session.calls[-4:]
    client.create_webhook("https://h.test/a", ["bounced"])
    client.create_webhook("https://h.test/b", ["bounced"], domain="acme.com")
    hooks = [kwargs.get("json") for args, kwargs in session.calls[-2:]]
    assert hooks == [{"url": "https://h.test/a", "events": ["bounced"]},
                     {"url": "https://h.test/b", "events": ["bounced"], "domain": "acme.com"}]
    del session.calls[-2:]
    seen = [(args[0], args[1].replace("https://example.test/api/v1", ""), kwargs.get("json"), kwargs.get("params"))
            for args, kwargs in session.calls]
    assert seen == [
        ("GET", "/smtp-passwords", None, {"domain": "acme.com"}),
        ("POST", "/smtp-passwords", {"domain": "acme.com", "name": "WordPress"}, None),
        ("DELETE", "/smtp-passwords/pw%2F1", None, None),
        ("GET", "/api-keys", None, None),
        ("POST", "/api-keys", {"name": "Bot", "access": "agent", "domain": "acme.com"}, None),
        ("POST", "/api-keys", {"name": "Plain"}, None),
        ("DELETE", "/api-keys/k1", None, None),
        ("GET", "/inbound", None, {"limit": 5, "unread": "1"}),
    ]


def test_missing_permission_is_on_the_error():
    body = {"error": "forbidden", "message": "This API key doesn't have inbound access", "missing_permission": "inbound"}
    with pytest.raises(APIError) as caught:
        ZaSend("key", session=Session(Response(body, 403, False))).list_inbound_messages()
    assert caught.value.status_code == 403
    assert caught.value.missing_permission == "inbound"


def test_create_upload_sends_the_file_as_multipart(tmp_path):
    path = tmp_path / "invoice.pdf"
    path.write_bytes(b"%PDF-1.4 test")
    session = Session(Response({"upload_id": "up_1", "filename": "invoice.pdf"}, status_code=201))
    client = ZaSend("key", base_url="https://example.test/api/v1", session=session)

    result = client.create_upload(str(path))

    args, kwargs = session.calls[0]
    assert args == ("POST", "https://example.test/api/v1/uploads")
    name, handle = kwargs["files"]["file"]
    assert name == "invoice.pdf"
    assert kwargs["json"] is None
    assert result["upload_id"] == "up_1"

    with open(path, "rb") as handle:
        client.create_upload(handle, filename="renamed.pdf")
    assert session.calls[1][1]["files"]["file"][0] == "renamed.pdf"


def test_upload_link_and_key_for_one_address():
    session = Session(Response({"upload_id": "up_2", "upload_url": "https://zasend.com/api/v1/uploads/t"}, status_code=201))
    client = ZaSend("key", base_url="https://example.test/api/v1", session=session)

    assert client.create_upload_link()["upload_id"] == "up_2"
    assert session.calls[0][0] == ("POST", "https://example.test/api/v1/upload-links")

    client.create_api_key("Support agent", access="agent", domain="acme.com", address="support@acme.com")
    assert session.calls[1][1]["json"] == {"name": "Support agent", "access": "agent", "domain": "acme.com",
                                           "address": "support@acme.com"}


def test_plain_requests_send_no_files_argument():
    session = Session(Response({"success": True}))
    ZaSend("key", base_url="https://example.test/api/v1", session=session).send_email(to="a@b.c")
    assert "files" not in session.calls[0][1]
