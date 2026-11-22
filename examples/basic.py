import os
from zasend import ZaSend


client = ZaSend(api_key=os.environ["ZASEND_API_KEY"])

result = client.send_email(
    **{
        "from": "zaSend <noreply@zasend.com>",
        "to": "user@example.com",
        "subject": "Hello from zaSend",
        "text": "This message was sent with the zaSend Python client.",
    }
)

print(result)
