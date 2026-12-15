"""Startet beide Skripte mit automatischer Wiederholung bei Verbindungsfehlern."""
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def with_retries(session):
    retry = Retry(total=2, connect=2, read=0, status=0, backoff_factor=15,
                  allowed_methods=['GET'])
    adapter = HTTPAdapter(max_retries=retry)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    return session


import update_menus
with_retries(update_menus.S)
update_menus.main()

import extra_restaurants
extra_restaurants.requests.get = with_retries(requests.Session()).get
extra_restaurants.main()
