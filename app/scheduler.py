"""Starts the timed jobs: `python -m app.scheduler`. The jobs are safe to repeat."""

import time

from app.core.config import get_settings
from app.jobs import clean_up, insurance_alerts, sample_tick, ticket_deadlines

EVERY = 5
if __name__ == "__main__":
    beat = 0
    while True:
        if beat % (60 // EVERY) == 0:
            ticket_deadlines.send()
        if beat % (3600 // EVERY) == 0:
            insurance_alerts.send()
            clean_up.send()
        if get_settings().sample_data_enabled:
            sample_tick.send()
        beat += 1
        time.sleep(EVERY)
