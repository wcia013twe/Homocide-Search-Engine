"""Bounded rate-limit recovery; output correction retries belong to the caller."""
from urllib.parse import quote
from time import sleep
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import requests


def invoke_model(client, endpoint, body, usage=None):
    for attempt in range(3):
        complete = usage('model', endpoint, request=body) if usage else None
        response = requests.post(
            f"{client.config.host.rstrip('/')}/serving-endpoints/{quote(endpoint, safe='')}/invocations",
            headers=client.config.authenticate(), json=body, timeout=(10, 90))
        if response.status_code == 429 and attempt < 2:
            delay = (5, 15)[attempt]
            header = response.headers.get('Retry-After')
            if header:
                try:
                    delay = float(header)
                except ValueError:
                    try:
                        delay = (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()
                    except (ValueError, TypeError, OverflowError):
                        pass
            # Do not retry earlier than a long provider-requested cooldown.
            if not 0 <= delay <= 60:
                response.raise_for_status()
            response.close()
            sleep(delay)
            continue
        response.raise_for_status()
        payload = response.json()
        if complete:
            complete(usage=payload.get('usage'))
        return payload
