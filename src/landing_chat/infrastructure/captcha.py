import httpx

from ..application.ports import Unavailable


class Turnstile:
    def __init__(self, secret):
        self.secret = secret

    async def verify(self, token, ip):
        if not self.secret:
            raise Unavailable("captcha_unavailable")
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                result = await client.post(
                    "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                    data={"secret": self.secret, "response": token, "remoteip": ip},
                )
                result.raise_for_status()
                return result.json()["success"] is True
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise Unavailable("captcha_unavailable") from exc
