"""Provider failures safe to pass from either engine to the hub."""
import requests


def detail(error):
    if isinstance(error, requests.RequestException) or "://" in str(error):
        status = getattr(getattr(error, "response", None), "status_code", None)
        return type(error).__name__ + (" HTTP %s" % status if status else "")
    return str(error)
