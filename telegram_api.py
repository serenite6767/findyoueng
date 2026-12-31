import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class APIError(Exception):
    """Telegram explicitly rejected this request."""


class Telegram:
    def __init__(self, token):
        self.base = f'https://api.telegram.org/bot{token}/'

    def __call__(self, method, **data):
        request = Request(self.base + method, json.dumps(data).encode(),
                          {'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=45) as response:
                result = json.load(response)
        except HTTPError as exc:
            if exc.code >= 500:
                raise OSError(f'{method}: Telegram HTTP {exc.code}') from None
            result = json.load(exc)
        except OSError as exc:
            raise OSError(f"{method}: {getattr(exc, 'reason', exc)}") from None
        if not result['ok']:
            raise APIError(f"{method}: {result['description']}")
        return result['result']
