import os
from zasend import ZaSend


client = ZaSend(api_key=os.environ["ZASEND_API_KEY"])

result = client.send_template_email(
    from_email="zaSend <noreply@zasend.com>",
    to="user@example.com",
    template="welcome",
    variables={"name": "Ada"},
)

print(result)
