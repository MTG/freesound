from requests.adapters import HTTPAdapter


class TimeoutAdapter(HTTPAdapter):
    """Requests adapter that lets us force a timeout."""

    def __init__(self, timeout):
        super().__init__()
        self.timeout = timeout

    def send(self, request, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = self.timeout
        return super().send(request, **kwargs)
