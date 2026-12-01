"""Single-attempt model transport; correction retries belong to the caller."""
from urllib.parse import quote
import requests


def invoke_model(client, endpoint, body, usage=None):
    complete = usage('model', endpoint, request=body) if usage else None
    response = requests.post(
        f"{client.config.host.rstrip('/')}/serving-endpoints/{quote(endpoint, safe='')}/invocations",
        headers=client.config.authenticate(), json=body, timeout=(10, 90))
    response.raise_for_status()
    payload = response.json()
    if complete:
        complete(usage=payload.get('usage'))
    return payload
