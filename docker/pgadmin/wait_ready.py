"""Wait until pgAdmin answers on its loopback address. On a new settings volume it takes a while to initialise after the
container reports healthy, so `make pgadmin` waits here before it says the page is up. Exits 1 after two minutes."""

import sys
import time
import urllib.request

URL = "http://127.0.0.1:5050/misc/ping"

for _ in range(60):
    try:
        with urllib.request.urlopen(URL, timeout=3) as response:
            if response.status == 200:
                sys.exit(0)
    except OSError:
        pass
    time.sleep(2)
sys.exit("pgAdmin did not answer on 127.0.0.1:5050 within two minutes; see: docker compose --profile tools logs pgadmin")
